#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TC10 签后回改 · 并发双请求 · 双会话抢回拨（端到端 race 脚本）

场景（对应工单「签后回改并发双请求 scripts/race_tc10_revoke_cert.py 双会话抢回拨」）：
  1. 两个独立 dispatcher 会话分别登录（两个 token / 两条会话）；
  2. 引导数据：BATC-08 硫化批 + BAL-08 动平衡 + UNI-08 均匀席，并把 CERT-08 签发落锁；
  3. Barrier 齐发，两个会话同时 POST /api/certs/CERT-08/rollback 抢回拨草稿；
  4. 断言两路均被签章回拨闸同事务拒绝：HTTP 409 + CERT_SIGNED_LOCKED + 中文拒因；
  5. 断言无 "database is locked"；正式签仍 已签发、签章锁 LOCKED、动平衡绑签仍 BOUND；
  6. 断言影子双写：本次新增 2 张回改票 + 2 条影子边，跨表联查 accounts_match；
  7. 断言外发核验附页对账灯仍绿（正式已签集合未被回拨污染）。

仅依赖 Python 标准库，系统 python3 亦可运行：
  python3 scripts/race_tc10_revoke_cert.py --base http://127.0.0.1:14409
退出码：0 = 全部自检通过；1 = 存在失败断言。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import urllib.error
import urllib.request

CODE_LOCKED = "CERT_SIGNED_LOCKED"
SIGNED = "已签发"
DRAFT = "草稿"
CERT_NO = "CERT-08"
BATCH_NO = "BATC-08"
BAL_NO = "BAL-08"
UNI_NO = "UNI-08"


class Client:
    """极简 HTTP 客户端：每实例一条独立登录会话（独立 token）。"""

    def __init__(self, base: str, name: str):
        self.base = base.rstrip("/")
        self.name = name
        self.token: str | None = None

    def call(self, method: str, path: str, body=None, timeout: float = 30.0):
        url = self.base + path
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["X-Tirecure-Token"] = self.token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                status = resp.status
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            status = e.code
        except Exception as e:  # 连接级失败也要带回，便于断言/排障
            return 0, {"_transport_error": repr(e)}, time.perf_counter() - t0
        elapsed = time.perf_counter() - t0
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = {"_raw": raw}
        return status, parsed, elapsed

    def login(self, username: str, password: str) -> dict:
        st, data, _ = self.call("POST", "/api/login",
                                {"username": username, "password": password})
        if st != 200 or not data.get("token"):
            raise RuntimeError(f"[{self.name}] 登录失败 status={st} data={data}")
        self.token = data["token"]
        return data


class Checker:
    def __init__(self):
        self.failures: list[str] = []
        self.passes: list[str] = []

    def expect(self, cond: bool, ok_msg: str, fail_msg: str):
        if cond:
            self.passes.append(ok_msg)
            print(f"  [PASS] {ok_msg}")
        else:
            self.failures.append(fail_msg)
            print(f"  [FAIL] {fail_msg}")

    def summary(self) -> bool:
        print("\n" + "=" * 72)
        print(f"自检项 {len(self.passes)} 通过 / {len(self.failures)} 失败")
        for f in self.failures:
            print(f"  - {f}")
        print("=" * 72)
        return not self.failures


def find_item(client: Client, path: str, key: str, value: str) -> dict | None:
    st, data, _ = client.call("GET", path)
    if st != 200 or not isinstance(data.get("items"), list):
        return None
    for it in data["items"]:
        if str(it.get(key)) == str(value):
            return it
    return None


def ensure_bootstrap(admin: Client, chk: Checker) -> int:
    """保证 CERT-08 及其绑签附页来源行存在且已签发落锁；返回 cert_id。"""
    cert = find_item(admin, "/api/certs", "cert_no", CERT_NO)
    chk.expect(cert is not None, f"种子签 {CERT_NO} 存在", f"找不到 {CERT_NO}（服务端是否已 boot/seed？）")
    if cert is None:
        raise RuntimeError("CERT-08 missing")
    cert_id = int(cert["id"])

    # 绑签来源行：存在则跳过，缺失才创建（脚本可重复执行）
    if find_item(admin, "/api/batches", "batch_no", BATCH_NO) is None:
        st, d, _ = admin.call("POST", "/api/batches", {
            "batch_no": BATCH_NO, "mold_lot": "MOLD-08", "charge_pcs": 16,
            "status": "已完成", "note": "race-script-bootstrap"})
        chk.expect(st == 200, f"引导硫化批 {BATCH_NO} 已建", f"创建 {BATCH_NO} 失败 {st} {d}")
    else:
        print(f"  [BOOT] {BATCH_NO} 已存在，跳过")
    if find_item(admin, "/api/balances", "bal_no", BAL_NO) is None:
        st, d, _ = admin.call("POST", "/api/balances", {
            "bal_no": BAL_NO, "batch_no": BATCH_NO, "gram_mm": 12.5,
            "status": "已完成", "note": "race-script-bootstrap"})
        chk.expect(st == 200, f"引导动平衡 {BAL_NO} 已建", f"创建 {BAL_NO} 失败 {st} {d}")
    else:
        print(f"  [BOOT] {BAL_NO} 已存在，跳过")
    if find_item(admin, "/api/unifys", "uni_no", UNI_NO) is None:
        st, d, _ = admin.call("POST", "/api/unifys", {
            "uni_no": UNI_NO, "batch_no": BATCH_NO, "rfv": 8.2,
            "status": "已完成", "note": "race-script-bootstrap"})
        chk.expect(st == 200, f"引导均匀席 {UNI_NO} 已建", f"创建 {UNI_NO} 失败 {st} {d}")
    else:
        print(f"  [BOOT] {UNI_NO} 已存在，跳过")

    st, detail, _ = admin.call("GET", f"/api/certs/{cert_id}/detail")
    chk.expect(st == 200, f"签详情可读 id={cert_id}", f"签详情读取失败 {st}")
    if detail.get("cert", {}).get("status") != SIGNED:
        st, d, _ = admin.call("POST", f"/api/certs/{cert_id}/sign",
                              {"reason": "race 脚本引导：出厂签发并外发"})
        chk.expect(st == 200 and d.get("item", {}).get("status") == SIGNED,
                   f"{CERT_NO} 已签发并落签章锁", f"签发失败 {st} {d}")
    else:
        print(f"  [BOOT] {CERT_NO} 已是「{SIGNED}」，跳过签发（锁应已在）")
    return cert_id


def race_one(client: Client, cert_id: int, session_id: str, barrier: Barrier) -> dict:
    body = {
        "reason": f"并发抢回拨-{session_id}：内勤试图把已外发签回拨草稿",
        "session_id": session_id,
        "request_id": uuid.uuid4().hex,
        "target_status": DRAFT,
    }
    barrier.wait(timeout=15)  # 双会话齐发
    t0 = time.perf_counter()
    status, data, elapsed = client.call(
        "POST", f"/api/certs/{cert_id}/rollback", body, timeout=30.0)
    wall = time.perf_counter() - t0
    return {"session": session_id, "status": status, "data": data,
            "call_elapsed": elapsed, "wall": wall, "request_id": body["request_id"]}


def main() -> int:
    ap = argparse.ArgumentParser(description="TC10 签后回改双会话并发抢回拨 race 脚本")
    ap.add_argument("--base", default="http://127.0.0.1:14409", help="服务根地址")
    ap.add_argument("--username", default="dispatcher")
    ap.add_argument("--password", default="tirecure")
    args = ap.parse_args()

    started = time.perf_counter()
    chk = Checker()
    run_id = uuid.uuid4().hex[:8]
    sess_a = f"race-A-{run_id}"
    sess_b = f"race-B-{run_id}"

    print(f"[TC10-RACE] base={args.base} run_id={run_id}")
    print("[1/6] 建立三个会话：admin 引导 + 两个抢回拨会话（双会话）")
    admin = Client(args.base, "admin")
    racer_a = Client(args.base, "racer-A")
    racer_b = Client(args.base, "racer-B")
    for c in (admin, racer_a, racer_b):
        try:
            c.login(args.username, args.password)
            print(f"  [LOGIN] {c.name} token={c.token[:8]}…")
        except Exception as e:
            print(f"[FATAL] {e}\n请先启动服务（TIRECURE_PORT=14409 python backend/main.py）")
            return 2

    print("[2/6] 引导数据并签发 CERT-08（签发占用 + 绑签附页落边）")
    cert_id = ensure_bootstrap(admin, chk)

    print("[3/6] 记录赛前对账基线")
    st, rec0, _ = admin.call("GET", f"/api/tc10/reconcile?cert_no={CERT_NO}")
    chk.expect(st == 200, "赛前跨表对账可读", f"赛前对账失败 {st}")
    base_tickets = (rec0.get("counts") or {}).get("tickets", 0)
    base_edges = (rec0.get("counts") or {}).get("edges", 0)
    print(f"  [BASE] tickets={base_tickets} edges={base_edges} "
          f"accounts_match={rec0.get('accounts_match')}")

    print(f"[4/6] Barrier 齐发：{sess_a} 与 {sess_b} 同时抢回拨 CERT-08")
    barrier = Barrier(2)
    race_t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(race_one, racer_a, cert_id, sess_a, barrier)
        fut_b = pool.submit(race_one, racer_b, cert_id, sess_b, barrier)
        res_a = fut_a.result(timeout=40)
        res_b = fut_b.result(timeout=40)
    race_wall = time.perf_counter() - race_t0
    results = [res_a, res_b]
    for r in results:
        payload_text = json.dumps(r["data"], ensure_ascii=False)
        print(f"  [RACE {r['session']}] HTTP {r['status']} "
              f"耗时 {r['call_elapsed']*1000:.1f}ms code={r['data'].get('code')} "
              f"refused={r['data'].get('refused')}")
        print(f"    reason: {r['data'].get('error') or r['data']}")
        chk.expect("database is locked" not in payload_text,
                   f"{r['session']} 无 database is locked",
                   f"{r['session']} 出现 sqlite 锁错误：{payload_text[:300]}")
        chk.expect(r["status"] == 409,
                   f"{r['session']} 回拨被拒 HTTP 409",
                   f"{r['session']} 期望 409 实际 {r['status']}")
        chk.expect(r["data"].get("code") == CODE_LOCKED,
                   f"{r['session']} 稳定错误码 {CODE_LOCKED}",
                   f"{r['session']} code={r['data'].get('code')}")
        chk.expect(r["data"].get("refused") is True,
                   f"{r['session']} 载荷 refused=true",
                   f"{r['session']} refused 非 true")
        reason = str(r["data"].get("error") or r["data"].get("reason") or "")
        chk.expect(SIGNED in reason and DRAFT in reason,
                   f"{r['session']} 拒因含「{SIGNED}」「{DRAFT}」",
                   f"{r['session']} 拒因文案不符：{reason}")

    print("[5/6] 赛后核验：正式签 / 签章锁 / 绑签 / 附页灯 / 跨表双写")
    st, detail, _ = admin.call("GET", f"/api/certs/{cert_id}/detail")
    cert = detail.get("cert") or {}
    lock = detail.get("lock") or {}
    chk.expect(cert.get("status") == SIGNED,
               f"正式表 CERT-08 仍为「{SIGNED}」（回改正式不立）",
               f"正式态被改写为 {cert.get('status')}")
    chk.expect(lock.get("lock_state") == "LOCKED",
               "签章边 cert_sign_lock=LOCKED（已签发未解）",
               f"锁状态异常：{lock.get('lock_state')}")
    ticket_sessions = {t.get("session_id") for t in detail.get("tickets", [])}
    chk.expect(sess_a in ticket_sessions and sess_b in ticket_sessions,
               f"两条会话回改票均在签详情留痕（{sess_a} / {sess_b}）",
               f"签详情票会话集合缺项：{ticket_sessions}")
    latest = detail.get("latest_rejection") or {}
    chk.expect(latest.get("code") == CODE_LOCKED and latest.get("reason"),
               "签详情 latest_rejection 含稳定码与中文拒因",
               f"签详情拒因缺失：{latest}")

    bal = find_item(admin, "/api/balances", "bal_no", BAL_NO) or {}
    chk.expect(bal.get("binding_state") == "BOUND" and bal.get("cert_no") == CERT_NO
               and bal.get("cert_lock_state") == "LOCKED",
               f"动平衡挂签 {BAL_NO} 不熄：BOUND → {CERT_NO} / LOCKED",
               f"动平衡挂签异常：{ {k: bal.get(k) for k in ('cert_no','binding_state','cert_lock_state','signed')} }")

    st, appx, _ = admin.call("GET", f"/api/verify/appendix?ref={CERT_NO}")
    lamp = appx.get("lamp") or {}
    chk.expect(st == 200 and lamp.get("state") == "green",
               f"外发核验附页对账灯保持绿灯（{lamp.get('label')}）",
               f"核验灯误红：state={lamp.get('state')} reasons={lamp.get('reasons')}")
    chk.expect(appx.get("formal_signed") is True and appx.get("digest_match") is True
               and appx.get("formal_matches_snapshot") is True,
               "外发核验仍读已签集合：formal_signed/digest/快照一致",
               "已签集合对照失败")
    bound_kinds = {(a.get("bind_kind"), a.get("ref_no"), a.get("state"))
                   for a in appx.get("appendix", [])}
    chk.expect(("balance", BAL_NO, "BOUND") in bound_kinds,
               f"核验附页含动平衡 {BAL_NO} BOUND 边",
               f"附页绑边异常：{bound_kinds}")

    st, rec1, _ = admin.call("GET", f"/api/tc10/reconcile?cert_no={CERT_NO}")
    c1 = rec1.get("counts") or {}
    new_tickets = c1.get("tickets", 0) - base_tickets
    new_edges = c1.get("edges", 0) - base_edges
    print(f"  [LEDGER] counts={c1} dual_write_match={rec1.get('dual_write_match')} "
          f"accounts_match={rec1.get('accounts_match')}")
    print(f"  [LEDGER] 本次新增 tickets=+{new_tickets} edges=+{new_edges}")
    chk.expect(c1.get("locks") == 1, "签章锁跨表恰 1 条（同签不重复落锁）",
               f"locks={c1.get('locks')} 期望 1")
    chk.expect(new_tickets == 2 and new_edges == 2,
               "双会话各写 1 票 1 边：新增票=2 新增影子边=2",
               f"新增双写数量异常 tickets=+{new_tickets} edges=+{new_edges}")
    chk.expect(c1.get("tickets") == c1.get("edges") and rec1.get("dual_write_match") is True,
               "回改票 ↔ 影子边跨表双写 1:1 联查一致",
               "票边双写不一致")
    chk.expect(rec1.get("formal_intact") is True and rec1.get("bindings_intact") is True
               and rec1.get("accounts_match") is True,
               "账实对账：formal_intact / bindings_intact / accounts_match 全 true",
               f"对账不符：{rec1.get('verdict')}")
    print(f"  [VERDICT] {rec1.get('verdict')}")

    total_wall = time.perf_counter() - started
    # 耗时自检：并发抢回拨墙钟应在合理区间（服务端 busy_timeout=10s，单请求超时 30s）
    timing_ok = race_wall < 20.0 and all(r["call_elapsed"] < 15.0 for r in results)
    chk.expect(timing_ok,
              f"耗时自检通过：并发墙钟 {race_wall:.3f}s，全程 {total_wall:.3f}s",
              f"耗时异常：race_wall={race_wall:.3f}s total={total_wall:.3f}s")

    ok = chk.summary()
    print(f"\n耗时自检：{'通过' if ok and timing_ok else '未通过'}"
          f"（双请求并发墙钟 {race_wall:.3f}s · 脚本全程 {total_wall:.3f}s · "
          f"两会话均 409 {CODE_LOCKED} · 账实对账 accounts_match={rec1.get('accounts_match')}）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
