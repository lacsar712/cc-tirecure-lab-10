# -*- coding: utf-8 -*-
"""TC10 测试装配。

- 把 backend/ 放上 sys.path，使 `from http_core import handle` 可用；
- 每个用例通过 ``world`` 夹具拿到独立 TIRECURE_DATA 临时库，互不串账；
- 全部业务断言走 ``http_core.handle``（与 Quart 适配层同一写口/读轨），
  跨表对账再用直连 sqlite 复核。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 后端模块首次导入前的会话级兜底目录（用例内会按 tmp_path 重新 reload db）
os.environ.setdefault("TIRECURE_DATA", tempfile.mkdtemp(prefix="tc10_pytest_session_"))

COOKIE = "tirecure_session"
TOKEN_HDR = "X-Tirecure-Token"


class World:
    """单测世界：独立数据库 + 进程内 HTTP 句柄 + 登录会话。"""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self.tmp_path = tmp_path
        self.data_dir = tmp_path / "data"
        monkeypatch.setenv("TIRECURE_DATA", str(self.data_dir))

        import importlib

        import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod

        import seed as seed_mod

        importlib.reload(seed_mod)
        import auth as auth_mod

        importlib.reload(auth_mod)
        from http_core import handle

        self.handle = handle
        db_mod.ensure_db()
        seed_mod.seed_data()
        auth_mod.ensure_users()
        self._tokens: dict[str, str] = {}

    # ---- HTTP 直连（不经网络，和 main.py 的 all_routes 同一 handle） ----
    def call(self, method: str, path: str, body: dict | None = None,
             token: str | None = None, cookies: dict | None = None,
             headers: dict | None = None) -> tuple[int, dict]:
        ck = dict(cookies or {})
        hd = dict(headers or {})
        if token:
            ck.setdefault(COOKIE, token)
            hd.setdefault(TOKEN_HDR, token)
        st, raw, _ct, _set_c, _del_c, _redir = self.handle(
            method, path, body or {}, ck, hd
        )
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:  # pragma: no cover - 诊断用
            data = {"_raw": raw.decode("utf-8", "replace")}
        return st, data

    def login(self, username: str = "dispatcher", password: str = "tirecure",
              key: str = "dispatcher") -> str:
        st, data = self.call(
            "POST", "/api/login", {"username": username, "password": password}
        )
        assert st == 200, f"login failed: {st} {data}"
        assert data.get("token"), data
        self._tokens[key] = data["token"]
        return data["token"]

    def token(self, key: str = "dispatcher") -> str:
        if key not in self._tokens:
            self.login(key=key)
        return self._tokens[key]

    # ---- 直连库复核（跨表联查账实） ----
    def query_one(self, sql: str, args: tuple = ()) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def query_all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def execute(self, sql: str, args: tuple = ()) -> None:
        with self.db.connect() as conn:
            conn.execute(sql, args)
            conn.commit()

    # ---- TC10 标准夹具：CERT-08 走完签发，挂好动平衡/均匀席附页 ----
    def seed_signed_cert08(self, *, batch_no: str = "BATC-08",
                           bal_no: str = "BAL-08", uni_no: str = "UNI-08",
                           create_batch: bool = True) -> dict:
        tok = self.token("dispatcher")

        def post(path: str, body: dict, token: str = tok):
            return self.call("POST", path, body, token=token)

        if create_batch:
            st, data = post("/api/batches", {
                "batch_no": batch_no, "mold_lot": "MOLD-08",
                "charge_pcs": 16, "status": "已完成", "note": "TC10账实同源批",
            })
            assert st == 200, ("batch seed", st, data)

        st, data = post("/api/balances", {
            "bal_no": bal_no, "batch_no": batch_no, "gram_mm": 12.5,
            "status": "已完成", "note": "TC10动平衡挂签",
        })
        assert st == 200, ("balance seed", st, data)

        st, data = post("/api/unifys", {
            "uni_no": uni_no, "batch_no": batch_no, "rfv": 8.2,
            "status": "已完成", "note": "TC10均匀席读签",
        })
        assert st == 200, ("uniformity seed", st, data)

        st, data = self.call("GET", "/api/certs", token=tok)
        assert st == 200, ("cert list", st, data)
        cert = next((r for r in data["items"] if r["cert_no"] == "CERT-08"), None)
        assert cert is not None, "seed CERT-08 missing"
        assert cert["status"] == "草稿", cert

        st, data = post(f"/api/certs/{cert['id']}/sign",
                        {"actor_hint": "dispatcher", "reason": "出厂签发外发"})
        assert st == 200, ("sign CERT-08", st, data)
        signed = data.get("item") or data.get("cert") or {}
        assert signed.get("status") == "已签发", data
        return {"cert": signed, "cert_id": cert["id"], "token": tok}


@pytest.fixture()
def world(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)
