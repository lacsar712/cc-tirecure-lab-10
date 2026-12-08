# -*- coding: utf-8 -*-
"""Framework-agnostic handlers; adapters translate Request/Response."""
from __future__ import annotations

import json
import re
from importlib import import_module
from pathlib import Path
import os

from auth import ensure_users, login, user_of
from db import ensure_db
from seed import seed_data
from session_util import COOKIE, TOKEN_HDR, current_user, require_login, require_write
from services.policy import policy_bundle, CertSignedLocked
from services import GATE_MOD

FRONTEND = Path(os.environ.get("LAB_FRONTEND") or str(Path(__file__).resolve().parents[1] / "frontend"))


def boot() -> None:
    ensure_users()
    ensure_db()
    seed_data()


def json_bytes(data, status: int = 200):
    return status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"


def html_bytes(name: str):
    path = FRONTEND / name
    if not path.is_file():
        return 404, b"not found", "text/plain"
    return 200, path.read_text(encoding="utf-8").encode("utf-8"), "text/html; charset=utf-8"


def static_bytes(rel: str):
    base = FRONTEND.resolve()
    fp = (FRONTEND / rel).resolve()
    if not str(fp).startswith(str(base)) or not fp.is_file():
        return 404, b"not found", "text/plain"
    ctype = "application/octet-stream"
    if fp.suffix == ".css":
        ctype = "text/css; charset=utf-8"
    elif fp.suffix == ".js":
        ctype = "application/javascript; charset=utf-8"
    return 200, fp.read_bytes(), ctype


def handle(method: str, path: str, body: dict | None, cookies: dict, headers: dict, path_params: dict | None = None):
    """Return (status, body_bytes, content_type, set_cookie|None, del_cookie|None, redirect|None)."""
    class R:
        pass
    req = R()
    req.cookies = cookies or {}
    req.headers = headers or {}
    req.json_body = body or {}
    req.query = {}
    if "?" in path:
        path, qs = path.split("?", 1)
        for part in qs.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                req.query[k] = v

    path_params = path_params or {}

    def _user():
        return current_user(req)

    if method == "GET" and path == "/login":
        st, b, ct = html_bytes("login.html")
        return st, b, ct, None, None, None
    if method == "GET" and path in ("/", ""):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        # first page
        from services import FIRST_PAGE
        st, b, ct = html_bytes(f"{FIRST_PAGE}.html")
        return st, b, ct, None, None, None
    if method == "GET" and path.endswith(".html"):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        st, b, ct = html_bytes(path.lstrip("/"))
        return st, b, ct, None, None, None
    if method == "GET" and path.startswith("/static/"):
        st, b, ct = static_bytes(path[len("/static/"):])
        return st, b, ct, None, None, None

    if method == "POST" and path == "/api/login":
        token = login(str((body or {}).get("username") or ""), str((body or {}).get("password") or ""))
        if not token:
            return json_bytes({"error": "用户名或密码错误"}, 401) + (None, None, None)
        st, b, ct = json_bytes({"ok": True, "user": user_of(token), "token": token})
        return st, b, ct, (COOKIE, token), None, None
    if method == "POST" and path == "/api/logout":
        st, b, ct = json_bytes({"ok": True})
        return st, b, ct, None, COOKIE, None
    if method == "GET" and path == "/api/me":
        try:
            u = require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes({"user": u}) + (None, None, None)
    if method == "GET" and path == "/api/policy":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(policy_bundle()) + (None, None, None)

    gate = import_module(f"services.{GATE_MOD}")
    if method == "GET" and path.startswith("/api/gate/snapshot"):
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.snapshot(req.query.get("ref") or req.query.get("batch_no") or "")) + (None, None, None)
    if method == "GET" and path == "/api/gate/triage":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.triage()) + (None, None, None)
    if method == "GET" and path == "/api/gate/board":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.board()) + (None, None, None)

    # ================= TC10：签后锁 / 核验附页 / 影子回改双轨 =================
    from services import tc10_lock

    def _login_or_401():
        try:
            return require_login(req), None
        except PermissionError:
            return None, json_bytes({"error": "未登录"}, 401) + (None, None, None)

    def _write_or_403():
        try:
            return require_write(req), None
        except PermissionError as e:
            # 未认证 -> 401（前端跳登录）；已登录但只读角色 -> 403
            if not current_user(req):
                return None, json_bytes({"error": "未登录"}, 401) + (None, None, None)
            return None, json_bytes({"error": str(e)}, 403) + (None, None, None)

    if method == "GET" and path == "/api/verify/appendix":
        _u, denied = _login_or_401()
        if denied:
            return denied
        return json_bytes(tc10_lock.appendix(
            req.query.get("ref") or req.query.get("cert_no") or ""
        )) + (None, None, None)

    if method == "GET" and path == "/api/tc10/reconcile":
        _u, denied = _login_or_401()
        if denied:
            return denied
        ref = req.query.get("cert_no") or req.query.get("ref") or ""
        return json_bytes(tc10_lock.reconcile(ref)) + (None, None, None)

    if method == "GET" and path == "/api/tc10/source":
        _u, denied = _login_or_401()
        if denied:
            return denied
        return json_bytes(tc10_lock.source_reconcile(
            req.query.get("batch_no") or req.query.get("ref") or ""
        )) + (None, None, None)

    m = re.fullmatch(r"/api/certs/(\d+)/detail", path)
    if method == "GET" and m:
        _u, denied = _login_or_401()
        if denied:
            return denied
        try:
            return json_bytes(tc10_lock.cert_detail(int(m.group(1)))) + (None, None, None)
        except ValueError as e:
            return json_bytes({"error": str(e)}, 404) + (None, None, None)

    m = re.fullmatch(r"/api/certs/(\d+)/sign", path)
    if method == "POST" and m:
        u, denied = _write_or_403()
        if denied:
            return denied
        try:
            detail = tc10_lock.sign_cert(
                int(m.group(1)), u["username"], str((body or {}).get("reason") or "出厂签发并外发")
            )
        except ValueError as e:
            return json_bytes({"error": str(e)}, 400) + (None, None, None)
        return json_bytes({"ok": True, "item": detail["cert"], "cert": detail["cert"],
                           "detail": detail}) + (None, None, None)

    m = re.fullmatch(r"/api/certs/(\d+)/rollback", path)
    if method == "POST" and m:
        u, denied = _write_or_403()
        if denied:
            return denied
        try:
            result = tc10_lock.request_rollback(
                int(m.group(1)), u["username"],
                reason=str((body or {}).get("reason") or ""),
                session_id=str((body or {}).get("session_id") or ""),
                request_id=str((body or {}).get("request_id") or ""),
                target_status=str((body or {}).get("target_status") or "草稿"),
            )
        except CertSignedLocked as e:
            return json_bytes(e.payload, e.http_status) + (None, None, None)
        except ValueError as e:
            return json_bytes({"error": str(e)}, 400) + (None, None, None)
        return json_bytes({"ok": True, "item": result.get("cert"),
                           "refused": False}) + (None, None, None)

    m = re.fullmatch(r"/api/balances/(\d+)/bind-cert", path)
    if method == "POST" and m:
        u, denied = _write_or_403()
        if denied:
            return denied
        try:
            binding = tc10_lock.bind_balance(
                int(m.group(1)), str((body or {}).get("cert_no") or ""), u["username"]
            )
        except CertSignedLocked as e:
            return json_bytes(e.payload, e.http_status) + (None, None, None)
        except ValueError as e:
            return json_bytes({"error": str(e)}, 400) + (None, None, None)
        return json_bytes({"ok": True, "binding": binding}) + (None, None, None)

    m = re.fullmatch(r"/api/balances/(\d+)/unbind", path)
    if method == "POST" and m:
        u, denied = _write_or_403()
        if denied:
            return denied
        try:
            binding = tc10_lock.unbind_balance(
                int(m.group(1)), str((body or {}).get("cert_no") or ""),
                u["username"], str((body or {}).get("reason") or "")
            )
        except CertSignedLocked as e:
            return json_bytes(e.payload, e.http_status) + (None, None, None)
        except ValueError as e:
            return json_bytes({"error": str(e)}, 400) + (None, None, None)
        return json_bytes({"ok": True, "binding": binding}) + (None, None, None)
    # ============================== TC10 路由结束 ==============================

    from services import API_MAP
    for slug, modname in API_MAP.items():
        base = f"/api/{slug}"
        if path == base and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes({"items": svc.list_items()}) + (None, None, None)
        if path == base + "/summary" and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes(svc.summarize()) + (None, None, None)
        if path == base and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.create_item(body or {}, u["username"])
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)
        if path.startswith(base + "/") and path.endswith("/status") and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            parts = path.strip("/").split("/")
            # api/{slug}/{id}/status
            try:
                item_id = int(parts[2])
            except Exception:
                return json_bytes({"error": "bad id"}, 400) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.update_status(item_id, str((body or {}).get("status") or ""), u["username"])
            except CertSignedLocked as e:
                return json_bytes(e.payload, e.http_status) + (None, None, None)
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)

    return 404, b"not found", "text/plain", None, None, None
