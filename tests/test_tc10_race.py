# -*- coding: utf-8 -*-
"""TC10 · 争用门：同一已签发 CERT-08 的签后并发双回改。

对应 scripts/race_tc10_revoke_cert.py 的双会话抢回拨：
- 两个独立登录会话（双 token）在屏障后同时打 rollback 写口；
- 闸口必须串行化（BEGIN IMMEDIATE + busy_timeout），两路都被同一道锁闸拒；
- 正式签态只可能是「已签发」，锁边唯一；
- 每次意图各落一张票 + 一条影子边（双写 1:1），跨表对账相符；
- 任何一路都不允许把 cure_cert 改成草稿，也不允许出现 database is locked 漏出。

实现前本文件应红（端点 404 / 回拨成功等），实现后全绿。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

CODE_LOCKED = "CERT_SIGNED_LOCKED"
SIGNED = "已签发"


def _concurrent_rollback(world, cert_id, sessions, *, fanout=2):
    """sessions: [(session_label, token), ...]；每路一个线程，屏障齐发。"""
    barrier = threading.Barrier(fanout)
    results: list[tuple[str, int, dict]] = []
    lock = threading.Lock()

    def worker(idx: int, label: str, token: str):
        barrier.wait()
        st, data = world.call(
            "POST", f"/api/certs/{cert_id}/rollback",
            {"reason": f"争用抢回拨-{label}", "session_id": label,
             "target_status": "草稿", "request_id": f"req-{label}-{idx}"},
            token=token,
        )
        with lock:
            results.append((label, st, data))

    tasks = []
    with ThreadPoolExecutor(max_workers=fanout) as pool:
        for i, (label, tok) in enumerate(sessions[:fanout]):
            tasks.append(pool.submit(worker, i, label, tok))
        for t in tasks:
            t.result(timeout=30)
    return results


def test_race_two_sessions_dual_rollback_both_refused_and_ledger_consistent(world):
    """争用-1：双会话齐发双请求，两路皆 409 锁拒，正式签与双写台账一致。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    ta = world.login("dispatcher", "tirecure", key="race-A")
    tb = world.login("dispatcher", "tirecure", key="race-B")

    results = _concurrent_rollback(
        world, cert_id, [("race-A", ta), ("race-B", tb)], fanout=2
    )

    assert len(results) == 2, results
    for label, st, data in results:
        assert st == 409, (label, st, data)
        assert data.get("code") == CODE_LOCKED, (label, data)
        assert "database is locked" not in str(data), (label, data)

    cert = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert cert["status"] == SIGNED

    locks = world.query_all(
        "SELECT id, lock_state FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
    )
    assert len(locks) == 1 and locks[0]["lock_state"] == "LOCKED"

    tickets = world.query_all(
        "SELECT ticket_no, session_id, formal_verdict FROM cert_rollback_ticket "
        "WHERE cert_id=? ORDER BY id",
        (cert_id,),
    )
    edges = world.query_all(
        "SELECT edge_no, ticket_id FROM cert_shadow_edge WHERE cert_id=? ORDER BY id",
        (cert_id,),
    )
    assert len(tickets) == 2, tickets
    assert len(edges) == 2, edges
    assert {t["session_id"] for t in tickets} == {"race-A", "race-B"}
    assert all(t["formal_verdict"] == "REJECTED" for t in tickets)
    # 1:1 双写：每条影子边的 ticket_id 恰好落在本签的票主键集合里
    ticket_pk_ids = sorted(t["id"] for t in world.query_all(
        "SELECT id FROM cert_rollback_ticket WHERE cert_id=?", (cert_id,)))
    edge_ticket_ids = sorted(e["ticket_id"] for e in edges)
    assert edge_ticket_ids == ticket_pk_ids

    st, rec = world.call("GET", "/api/tc10/reconcile?cert_no=CERT-08",
                         token=setup["token"])
    assert st == 200, rec
    assert rec["dual_write_match"] is True, rec
    assert rec["accounts_match"] is True, rec
    assert rec["counts"] == {"locks": 1, "tickets": 2, "edges": 2, "bound": 2}, rec

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08",
                          token=setup["token"])
    assert st == 200 and appx["lamp"]["state"] == "green", appx["lamp"]


def test_race_fanout_six_concurrent_rollbacks_never_rolls_cert_back(world):
    """争用-2：6 路并发抢拨压测，仍无一成功回拨，台账不重不漏。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    sessions = []
    for i in range(6):
        tok = world.login("dispatcher", "tirecure", key=f"race-fan-{i}")
        sessions.append((f"fan-{i}", tok))

    results = _concurrent_rollback(world, cert_id, sessions, fanout=6)
    assert len(results) == 6
    assert all(st == 409 and d.get("code") == CODE_LOCKED
               for _label, st, d in results), results

    cert = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert cert["status"] == SIGNED
    n_tickets = world.query_one(
        "SELECT COUNT(*) AS c FROM cert_rollback_ticket WHERE cert_id=?",
        (cert_id,),
    )["c"]
    n_edges = world.query_one(
        "SELECT COUNT(*) AS c FROM cert_shadow_edge WHERE cert_id=?", (cert_id,)
    )["c"]
    assert (n_tickets, n_edges) == (6, 6)

    st, rec = world.call("GET", "/api/tc10/reconcile?cert_no=CERT-08",
                         token=setup["token"])
    assert st == 200 and rec["accounts_match"] is True, rec


def test_race_concurrent_status_port_and_rollback_port_do_not_open_hole(world):
    """争用-3：专用回拨口与通用状态口同时抢，两路都拒，锁与绑签边不动。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    ta = world.login(key="race-port-A")
    tb = world.login(key="race-port-B")
    barrier = threading.Barrier(2)
    out: list[tuple[str, int, dict]] = []

    def via_rollback():
        barrier.wait()
        st, d = world.call("POST", f"/api/certs/{cert_id}/rollback",
                           {"reason": "race-port-rollback", "session_id": "port-A"},
                           token=ta)
        out.append(("rollback", st, d))

    def via_status():
        barrier.wait()
        st, d = world.call("POST", f"/api/certs/{cert_id}/status",
                           {"status": "草稿"}, token=tb)
        out.append(("status", st, d))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(via_rollback)
        f2 = pool.submit(via_status)
        f1.result(timeout=30)
        f2.result(timeout=30)

    assert {kind: (st, d.get("code")) for kind, st, d in out} == {
        "rollback": (409, CODE_LOCKED),
        "status": (409, CODE_LOCKED),
    }, out
    assert world.query_one(
        "SELECT status FROM cure_cert WHERE id=?", (cert_id,)
    )["status"] == SIGNED
    assert world.query_one(
        "SELECT state FROM cert_binding WHERE cert_id=? AND bind_kind='balance'",
        (cert_id,),
    )["state"] == "BOUND"
