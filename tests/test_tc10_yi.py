# -*- coding: utf-8 -*-
"""TC10 · 乙门：回改意图不可变快照旁路 + 两轨影子回改票 + 核验附页对账灯。

工单口径（乙边）：
- 回改意图进不可变快照旁路，跨表双写两轨影子回改票
  （cert_rollback_ticket + cert_shadow_edge，同一事务）；
- 正式签章始终「已签发」，升正/外发核验仍改读已签集合；
- 回改草稿沉只读归档，禁止签后解绑进入正式读轨；
- 外发核验附页的对账灯不得把回拨草稿误涂成「已解绑·齐套」假绿；
- 已签锁与回改影子边跨表双写联查，账实对账必须对得上。

注意：影子轨记录的是「意图」，永远不回写 cure_cert 正式态，也不参与绿灯判定。
"""
from __future__ import annotations

import json

CODE_LOCKED = "CERT_SIGNED_LOCKED"
SIGNED = "已签发"
DRAFT = "草稿"


def _rollback(world, cert_id, token, *, session="yi", reason="乙边回改意图"):
    return world.call(
        "POST", f"/api/certs/{cert_id}/rollback",
        {"reason": reason, "session_id": session, "target_status": DRAFT},
        token=token,
    )


def test_yi_rollback_intent_dual_writes_two_shadow_tracks(world):
    """乙-1：一次回改意图 = 不可变快照票 + 影子边，跨表双写且内容一致。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]

    st, data = _rollback(world, cert_id, tok, session="yi-dual")
    assert st == 409, (st, data)
    ticket_resp = data.get("ticket") or {}
    edge_resp = data.get("shadow_edge") or {}
    assert ticket_resp.get("ticket_no"), data
    assert edge_resp.get("edge_no"), data

    ticket = world.query_one(
        "SELECT * FROM cert_rollback_ticket WHERE ticket_no=?",
        (ticket_resp["ticket_no"],),
    )
    assert ticket is not None
    assert ticket["cert_no"] == "CERT-08"
    assert ticket["target_status"] == DRAFT
    assert ticket["intent"] == "ROLLBACK_TO_DRAFT"
    assert ticket["formal_verdict"] == "REJECTED"          # 甲：正式轨拒写
    assert ticket["shadow_state"] == "READONLY_ARCHIVE"    # 乙：沉只读归档
    assert ticket["track_a"] == "jia_formal_gate"
    assert ticket["track_b"] == "yi_shadow_dual_write"

    snap = json.loads(ticket["snapshot_json"])
    assert snap["cert"]["cert_no"] == "CERT-08"
    assert snap["cert"]["status"] == SIGNED               # 快照定格在签发态
    assert any(b["bind_kind"] == "balance" for b in snap.get("bindings", []))

    edge = world.query_one(
        "SELECT * FROM cert_shadow_edge WHERE edge_no=?",
        (edge_resp["edge_no"],),
    )
    assert edge is not None
    assert edge["ticket_id"] == ticket["id"]
    assert edge["ticket_no"] == ticket["ticket_no"]
    assert edge["edge_state"] == "READONLY_ARCHIVE"
    assert edge["track"] == "yi_shadow"
    assert json.loads(edge["snapshot_json"])["cert"]["status"] == SIGNED

    # 正式签章纹丝不动
    cert = world.query_one("SELECT status FROM cure_cert WHERE id=?", (cert_id,))
    assert cert["status"] == SIGNED
    lock = world.query_one(
        "SELECT lock_state FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
    )
    assert lock["lock_state"] == "LOCKED"


def test_yi_cross_table_reconcile_matches_lock_ticket_edge(world):
    """乙-2：已签锁 × 回改票 × 影子边跨表联查，双写账实相符。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]
    for i in range(2):
        st, _ = _rollback(world, cert_id, tok, session=f"yi-rec-{i}")
        assert st == 409

    st, rec = world.call("GET", "/api/tc10/reconcile?cert_no=CERT-08", token=tok)
    assert st == 200, (st, rec)
    assert rec["counts"]["locks"] == 1
    assert rec["counts"]["tickets"] == 2
    assert rec["counts"]["edges"] == 2
    assert rec["dual_write_match"] is True, rec
    assert rec["lock_matches_formal"] is True
    assert rec["formal_intact"] is True
    assert rec["accounts_match"] is True, rec
    assert "相符" in rec["verdict"]


def test_yi_appendix_lamp_true_green_reads_signed_set_after_shadow_attempt(world):
    """乙-3：影子回改票落档后，核验附页对账灯仍是「已签发·绑签齐套」真绿，
    且读轨明确是已签集合，不把影子意图当回拨事实。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]
    st, _ = _rollback(world, cert_id, tok, session="yi-lamp")
    assert st == 409

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08", token=tok)
    assert st == 200, (st, appx)
    lamp = appx["lamp"]
    assert lamp["state"] == "green", lamp
    assert lamp["reasons"] == []
    assert lamp["basis"] == "formal_signed_set"
    assert lamp.get("fake_green_blocked") is True
    assert "已签发" in lamp["label"]
    # 附页挂的是正式绑签边，不是影子票
    assert all(a["state"] == "BOUND" for a in appx["appendix"])
    assert len(appx.get("shadow_tickets") or []) == 1
    assert appx["shadow_readonly"] is True

    # 基线联读窗只有「表里有没有行」的粗灯，它对草稿/已签发一视同仁——
    # 这正是必须由核验对照窗钉死的假绿来源。
    st, snap = world.call("GET", "/api/gate/snapshot?ref=CERT-08", token=tok)
    cert_check = next(c for c in snap["readiness"]["checks"] if c["title"] == "certs")
    assert cert_check["ok"] is True  # 基线粗灯恒绿，不能作为核验结论


def test_yi_lamp_red_when_stolen_draft_pretends_complete_unbound(world):
    """乙-4（核心假绿）：夹具把已签发 CERT-08 偷回草稿后，核验附页对账灯
    必须亮红并给出回拨/态不符原因；绝不能涂成「已解绑·齐套」假绿。"""
    setup = world.seed_signed_cert08()
    cert_id = setup["cert_id"]
    tok = setup["token"]
    st, _ = _rollback(world, cert_id, tok, session="yi-fakegreen")
    assert st == 409

    # 已签发偷回草稿夹具（模拟旧洞/账外回拨）
    world.execute(
        "UPDATE cure_cert SET status=?, updated_at=? WHERE cert_no='CERT-08'",
        (DRAFT, "2026-12-08T12:05:00+08:00"),
    )

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08", token=tok)
    assert st == 200, (st, appx)
    lamp = appx["lamp"]
    assert lamp["state"] == "red", lamp
    assert lamp["reasons"], "红灯必须给出拒因/断点"
    joined = " | ".join(lamp["reasons"])
    assert ("草稿" in joined or "回拨" in joined), lamp
    # 不得出现假绿措辞
    assert "齐套" not in lamp["label"] or lamp["state"] == "red"
    assert not lamp.get("green"), lamp

    st, rec = world.call("GET", "/api/tc10/reconcile?cert_no=CERT-08", token=tok)
    assert st == 200
    assert rec["dual_write_match"] is True   # 影子双写账本身仍对得上
    assert rec["formal_intact"] is False     # 正式签态/锁一致性破了
    assert rec["accounts_match"] is False
    assert "不符" in rec["verdict"]

    # 动平衡绑签附页边仍 BOUND——假绿不能靠把边说成已解绑来凑
    bal = world.query_one(
        "SELECT state FROM cert_binding WHERE cert_no='CERT-08' AND bind_kind='balance'"
    )
    assert bal["state"] == "BOUND"


def test_yi_post_sign_unbind_refused_and_never_enters_formal_read_track(world):
    """乙-5：签后动平衡解绑写口同闸拒（409），绑签边保持 BOUND，
    正式读轨（核验附页）仍读到挂签。"""
    setup = world.seed_signed_cert08()
    tok = setup["token"]
    bal = world.query_one("SELECT id FROM balance_recheck WHERE bal_no='BAL-08'")
    assert bal is not None

    st, data = world.call(
        "POST", f"/api/balances/{bal['id']}/unbind",
        {"cert_no": "CERT-08", "reason": "签后试图解绑"}, token=tok,
    )
    assert st == 409, (st, data)
    assert data.get("code") == CODE_LOCKED, data

    binding = world.query_one(
        "SELECT state, released_at FROM cert_binding "
        "WHERE cert_no='CERT-08' AND bind_kind='balance'"
    )
    assert binding["state"] == "BOUND"
    assert binding["released_at"] is None

    st, appx = world.call("GET", "/api/verify/appendix?ref=CERT-08", token=tok)
    bal_att = next(a for a in appx["appendix"] if a["bind_kind"] == "balance")
    assert bal_att["state"] == "BOUND"
    assert appx["lamp"]["state"] == "green", appx["lamp"]

    # 只读账号同样不能解绑
    obs = world.login("observer", "tirecure", key="obs-yi")
    st, data = world.call(
        "POST", f"/api/balances/{bal['id']}/unbind",
        {"cert_no": "CERT-08"}, token=obs,
    )
    assert st == 403, (st, data)


def test_yi_balance_list_carries_locked_binding_for_page_lamp(world):
    """乙-6：动平衡页读轨每行带绑签/签锁状态，页面可同显「签后锁」。"""
    setup = world.seed_signed_cert08()
    tok = setup["token"]
    st, listing = world.call("GET", "/api/balances", token=tok)
    assert st == 200, listing
    row = next(r for r in listing["items"] if r["bal_no"] == "BAL-08")
    assert row.get("cert_no") == "CERT-08", row
    assert row.get("binding_state") == "BOUND", row
    assert row.get("cert_lock_state") == "LOCKED", row
    assert row.get("signed") is True, row
