# -*- coding: utf-8 -*-
"""TC10 · 甲门：已签发硫化签的签章回拨闸。

工单口径（甲边）：
- 签已外发，内勤把 CERT-08 回拨草稿 -> 回改写口必须同事务拒写；
- 正式签态始终「已签发」（回改正式不立）；
- 拒因必须落在签详情里（拒因在签详情）；
- 签章边锁住、动平衡挂签边不解绑（已签发未解）；
- 外发核验路由仍读已签集合、认旧签；
- 任何回改写口（专用 rollback 路由 / 通用 status 路由）收敛到同一道闸，
  不存在第二条能把已签发改成草稿的路（双回改只一路闸拒）。

这些用例在实现前应当全红（端点缺失/回拨当前会成功），实现后全绿。
"""
from __future__ import annotations

import json

import pytest

CODE_LOCKED = "CERT_SIGNED_LOCKED"
SIGNED = "已签发"
DRAFT = "草稿"


def _rollback(world, cert_id, token, *, reason="内勤回拨草稿", session="jia"):
    return world.call(
        "POST", f"/api/certs/{cert_id}/rollback",
        {"reason": reason, "session_id": session, "target_status": DRAFT},
        token=token,
    )


def test_jia_rollback_draft_refused_at_gate_and_official_state_holds(world):
    """甲-1：对已签发 CERT-08 点回草稿，写口拒；正式态不立为草稿。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]

    st, data = _rollback(world, cert_id, tok)

    assert st == 409, (st, data)
    assert data.get("code") == CODE_LOCKED, data
    reason = str(data.get("reason") or data.get("error") or "")
    assert "已签发" in reason and "草稿" in reason, data
    assert data.get("refused") is True

    row = world.query_one("SELECT * FROM cure_cert WHERE id=?", (cert_id,))
    assert row["status"] == SIGNED, f"正式签态被回拨: {row['status']}"

    lock = world.query_one(
        "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
    )
    assert lock is not None and lock["lock_state"] == "LOCKED"

    binding = world.query_one(
        "SELECT * FROM cert_binding WHERE cert_id=? AND bind_kind='balance'",
        (cert_id,),
    )
    assert binding is not None and binding["state"] == "BOUND"


def test_jia_rejection_reason_persisted_and_visible_in_cert_detail(world):
    """甲-2：拒因落票/落审计，并可在签详情读到。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]

    st, data = _rollback(
        world, cert_id, tok, reason="夜班内勤误操作回拨", session="jia-detail"
    )
    assert st == 409, (st, data)

    st, detail = world.call("GET", f"/api/certs/{cert_id}/detail", token=tok)
    assert st == 200, (st, detail)
    assert detail["cert"]["status"] == SIGNED
    rej = detail.get("latest_rejection")
    assert rej is not None, detail
    assert "回拨" in str(rej.get("reason")) or "草稿" in str(rej.get("reason"))
    assert rej.get("code") == CODE_LOCKED
    assert detail["lock"]["lock_state"] == "LOCKED"
    assert len(detail.get("tickets") or []) >= 1

    # 列表行也带最新拒因，签页表格可直接呈现
    st, listing = world.call("GET", "/api/certs", token=tok)
    row = next(r for r in listing["items"] if r["id"] == cert_id)
    assert row.get("lock_state") == "LOCKED"
    assert row.get("reject_reason"), row

    audits = world.query_all(
        "SELECT action, detail FROM audit_log WHERE table_name='cure_cert' "
        "AND row_id=? AND action LIKE '%rollback%' OR (table_name='cure_cert' "
        "AND row_id=? AND detail LIKE '%回拨%')",
        (cert_id, cert_id),
    )
    assert audits, "拒写必须留审计痕"


def test_jia_generic_status_write_port_is_same_gate(world):
    """甲-3：通用 /api/certs/<id>/status 回草稿同样被拒，不能绕闸。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]

    st, data = world.call(
        "POST", f"/api/certs/{cert_id}/status",
        {"status": DRAFT, "note": "绕过专用回拨口"}, token=tok,
    )
    assert st == 409, (st, data)
    assert data.get("code") == CODE_LOCKED, data

    row = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert row["status"] == SIGNED

    # 已签发 -> 已签发 的幂等状态提交不应被误伤
    st, data = world.call(
        "POST", f"/api/certs/{cert_id}/status",
        {"status": SIGNED}, token=tok,
    )
    assert st == 200, (st, data)
    assert data["item"]["status"] == SIGNED


def test_jia_observer_cannot_rollback_and_anonymous_is_rejected(world):
    """甲-4：只读账号/未登录连闸口都进不去。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]

    obs = world.login("observer", "tirecure", key="observer")
    st, data = _rollback(world, cert_id, obs)
    assert st == 403, (st, data)
    row = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert row["status"] == SIGNED

    st, data = world.call(
        "POST", f"/api/certs/{cert_id}/rollback", {"reason": "anon"}
    )
    assert st == 401, (st, data)


def test_jia_external_verify_still_recognizes_old_signed_cert_and_edge_held(world):
    """甲-5：拒写之后外发核验附页仍读已签集合，认 CERT-08 旧签，边未解绑。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]
    st, _ = _rollback(world, cert_id, tok)
    assert st == 409

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08", token=tok)
    assert st == 200, (st, appx)
    assert appx["read_track"] == "formal_signed_set"
    assert appx["cert"]["cert_no"] == "CERT-08"
    assert appx["cert"]["status"] == SIGNED
    assert appx["formal_signed"] is True
    assert appx["lock"]["lock_state"] == "LOCKED"
    assert appx["digest_match"] is True

    kinds = {a["bind_kind"]: a for a in appx["appendix"]}
    assert kinds["balance"]["ref_no"] == "BAL-08"
    assert kinds["balance"]["state"] == "BOUND"
    assert kinds["uniformity"]["ref_no"] == "UNI-08"
    assert kinds["uniformity"]["state"] == "BOUND"
    assert appx["lamp"]["state"] == "green", appx["lamp"]

    # 边表（动平衡绑签附页）确实未解绑
    edge = world.query_one(
        "SELECT state FROM cert_binding WHERE cert_no='CERT-08' AND bind_kind='balance'"
    )
    assert edge["state"] == "BOUND"


def test_jia_stolen_draft_tamper_still_pins_old_sign_and_flags_drift(world):
    """甲-6：偷回草稿夹具（直连库篡改，模拟旧洞/绕过）下，核验仍以已签锁
    快照认旧签，同时对照窗必须亮红报态漂移，绑签边仍不解。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]
    st, _ = _rollback(world, cert_id, tok)
    assert st == 409

    # 已签发偷回草稿夹具：绕过所有写口直接把正式表拨成草稿
    world.execute(
        "UPDATE cure_cert SET status=?, updated_at=? WHERE id=?",
        (DRAFT, "2026-12-08T12:00:00+08:00", cert_id),
    )

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08", token=tok)
    assert st == 200, (st, appx)
    # 外发核验仍认旧签：已签锁不可变快照里 CERT-08 仍是已签发
    assert appx["signed_cert"]["cert_no"] == "CERT-08"
    assert appx["signed_cert"]["status"] == SIGNED
    assert appx["lock"]["lock_state"] == "LOCKED"
    # 但对照灯不得把回拨草稿涂成绿
    assert appx["lamp"]["state"] == "red", appx["lamp"]
    assert any(("草稿" in r or "回拨" in r or "不符" in r)
               for r in appx["lamp"]["reasons"]), appx["lamp"]
    assert appx["lamp"].get("fake_green_blocked") is True
    # 动平衡挂签边不熄
    bal = next(a for a in appx["appendix"] if a["bind_kind"] == "balance")
    assert bal["state"] == "BOUND"


def test_jia_two_rollback_routes_converge_on_one_rejection_gate(world):
    """甲-7：同一签走专用回拨口与通用状态口两次回改，只可能被同一道闸拒，
    锁边唯一，正式态不动。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]

    st1, d1 = _rollback(world, cert_id, tok, session="double-1")
    st2, d2 = world.call(
        "POST", f"/api/certs/{cert_id}/status", {"status": DRAFT}, token=tok
    )
    assert (st1, d1.get("code")) == (409, CODE_LOCKED)
    assert (st2, d2.get("code")) == (409, CODE_LOCKED)

    row = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert row["status"] == SIGNED
    locks = world.query_all(
        "SELECT id FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
    )
    assert len(locks) == 1
    tickets = world.query_all(
        "SELECT gate, formal_verdict FROM cert_rollback_ticket WHERE cert_id=?",
        (cert_id,),
    )
    assert len(tickets) == 2
    assert all(t["gate"] == "cert_signed_lock_gate"
               and t["formal_verdict"] == "REJECTED" for t in tickets)


def test_jia_batch_source_same_chain_reconciles_by_batch_no(world):
    """甲-8：硫化批账实同源——按批号跨表联查能把 CERT-08 正式签串回批账。"""
    setup = world.seed_signed_cert08()
    tok = setup["token"]
    st, src = world.call(
        "GET", "/api/tc10/source?batch_no=BATC-08", token=tok
    )
    assert st == 200, (st, src)
    assert src["batch_no"] == "BATC-08"
    assert src["same_source"] is True, src
    certs = src["tables"]["certs"]
    assert any(c["cert_no"] == "CERT-08" and c["status"] == SIGNED for c in certs)
    assert any(b["bal_no"] == "BAL-08" for b in src["tables"]["balances"])
    assert any(u["uni_no"] == "UNI-08" for u in src["tables"]["unifys"])
