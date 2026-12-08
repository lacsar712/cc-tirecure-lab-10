# -*- coding: utf-8 -*-
"""TC10 · 出厂硫化签签后锁与回改影子双轨。

两条边、一套账：
- 正式轨（甲）：``cure_cert`` 一旦「已签发」即由 ``cert_sign_lock`` 锁住签章边；
  任何回拨草稿/签后解绑的正式写口都在同一把 ``BEGIN IMMEDIATE`` 事务里被拒，
  正式态不发生任何迁移。
- 影子轨（乙）：回改意图定格进不可变快照，同事务 1:1 双写
  ``cert_rollback_ticket``（回改票）与 ``cert_shadow_edge``（影子边），
  沉 ``READONLY_ARCHIVE``，永不回写正式表、永不进正式读轨。
- 外发核验附页只读 ``formal_signed_set``（已签锁快照 + 正式表一致性），
  对账灯对草稿漂移/解绑必红，绝不涂假绿。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from db import audit, connect, now_iso
from services.policy import (
    CERT_LOCK_GATE,
    CERT_LOCKED_CODE,
    DRAFT_STATUS,
    LOCK_STATE_LOCKED,
    SHADOW_ARCHIVED,
    SIGNED_STATUS,
    TRACK_JIA_FORMAL,
    TRACK_YI_SHADOW,
    CertSignedLocked,
)

_CORE_FIELDS = ("cert_no", "batch_no", "sign_grade", "status")


# ---------------------------------------------------------------- 基础工具

def _core(cert: dict[str, Any] | None) -> dict[str, Any]:
    cert = cert or {}
    return {k: cert.get(k) for k in _CORE_FIELDS}


def cert_digest(cert: dict[str, Any]) -> str:
    """签发瞬间正式签核心字段的稳定摘要。"""
    payload = json.dumps(_core(cert), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_cert(conn, ref: str | None) -> dict[str, Any] | None:
    ref = str(ref or "").strip()
    if not ref:
        return None
    if ref.isdigit():
        row = conn.execute("SELECT * FROM cure_cert WHERE id=?", (int(ref),)).fetchone()
        if row:
            return dict(row)
    row = conn.execute("SELECT * FROM cure_cert WHERE cert_no=?", (ref,)).fetchone()
    if row:
        return dict(row)
    row = conn.execute(
        "SELECT * FROM cure_cert WHERE batch_no=? ORDER BY id DESC LIMIT 1", (ref,)
    ).fetchone()
    return dict(row) if row else None


def get_cert(cert_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM cure_cert WHERE id=?", (cert_id,)).fetchone()
    return dict(row) if row else None


def _lamp(cert: dict | None, lock: dict | None, bindings: list[dict],
          digest_match: bool, formal_match: bool) -> dict[str, Any]:
    reasons: list[str] = []
    if cert is None:
        reasons.append("未找到核验对象，无法读取已签集合")
        return {
            "state": "red", "green": False,
            "label": "核验红灯 · 签不存在",
            "reasons": reasons, "basis": "formal_signed_set",
            "fake_green_blocked": True,
        }
    if cert.get("status") != SIGNED_STATUS:
        reasons.append(
            f"正式签态不成立：{cert.get('cert_no')} 当前为「{cert.get('status')}」，"
            "已签发签禁止回拨草稿，核验链已断"
        )
    if not lock or lock.get("lock_state") != LOCK_STATE_LOCKED:
        reasons.append("签章锁缺失或未锁定：已签发签必须持有 cert_sign_lock 锁边")
    else:
        if not digest_match:
            reasons.append("签摘要与已签锁快照不符：签章边疑似被篡改")
        if cert.get("status") == SIGNED_STATUS and not formal_match:
            reasons.append("正式表与已签锁快照不一致：疑似签后回拨")
    bal = [b for b in bindings if b.get("bind_kind") == "balance"]
    if not bal:
        reasons.append("动平衡绑签附页缺失：出厂签无动平衡挂签边")
    elif any(b.get("state") != "BOUND" for b in bal):
        reasons.append("动平衡绑签附页已解绑：签后解绑禁止进入正式读轨")
    green = not reasons
    return {
        "state": "green" if green else "red",
        "green": green,
        "label": "核验绿灯 · 已签发·绑签齐套" if green
        else "核验红灯 · 签后回拨/附页断链",
        "reasons": reasons,
        "basis": "formal_signed_set",
        "fake_green_blocked": True,
    }


# ---------------------------------------------------------------- 签发落锁

def _ensure_bindings(conn, cert: dict, actor: str, at: str) -> list[dict]:
    """按批号把动平衡复检/均匀性测记录挂到签的绑签附页边（BOUND）。"""
    bindings: list[dict] = []
    specs = (
        ("balance", "balance_recheck", "bal_no"),
        ("uniformity", "uniformity_check", "uni_no"),
    )
    for kind, table, no_col in specs:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE batch_no=?", (cert["batch_no"],)
        ).fetchall()
        for r in rows:
            ref_no = dict(r)[no_col]
            existing = conn.execute(
                "SELECT * FROM cert_binding WHERE cert_id=? AND bind_kind=? AND ref_no=?",
                (cert["id"], kind, ref_no),
            ).fetchone()
            if existing:
                bindings.append(dict(existing))
                continue
            cur = conn.execute(
                "INSERT INTO cert_binding(cert_id,cert_no,bind_kind,ref_no,batch_no,"
                "state,bound_by,bound_at,created_at) VALUES (?,?,?,?,?,'BOUND',?,?,?)",
                (cert["id"], cert["cert_no"], kind, ref_no, cert["batch_no"],
                 actor or "system", at, at),
            )
            row = conn.execute(
                "SELECT * FROM cert_binding WHERE id=?", (cur.lastrowid,)
            ).fetchone()
            bindings.append(dict(row))
    return bindings


def sign_cert(cert_id: int, actor: str, reason: str = "出厂签发并外发") -> dict:
    """签发：正式态置已签发，同事务落签章锁（不可变快照+摘要）与绑签附页。"""
    at = now_iso()
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM cure_cert WHERE id=?", (cert_id,)).fetchone()
        if not row:
            conn.rollback()
            raise ValueError("记录不存在")
        cert = dict(row)
        lock_row = conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
        ).fetchone()
        already = cert["status"] == SIGNED_STATUS and lock_row is not None
        if already:
            bindings = [dict(r) for r in conn.execute(
                "SELECT * FROM cert_binding WHERE cert_id=? ORDER BY id",
                (cert_id,)).fetchall()]
            lock = dict(lock_row)
            conn.commit()
        else:
            bindings = _ensure_bindings(conn, cert, actor, at)
            cert["status"] = SIGNED_STATUS
            cert["updated_at"] = at
            conn.execute(
                "UPDATE cure_cert SET status=?, updated_at=? WHERE id=?",
                (SIGNED_STATUS, at, cert_id),
            )
            digest = cert_digest(cert)
            snapshot = {
                "cert": cert, "bindings": bindings, "signed_at": at,
                "signed_by": actor or "system", "reason": reason,
            }
            snap_json = json.dumps(snapshot, ensure_ascii=False)
            if lock_row is None:
                cur = conn.execute(
                    "INSERT INTO cert_sign_lock(cert_id,cert_no,batch_no,sign_digest,"
                    "signed_snapshot_json,lock_state,signed_by,signed_at,lock_reason,"
                    "created_at) VALUES (?,?,?,?,?, 'LOCKED',?,?,?,?)",
                    (cert_id, cert["cert_no"], cert["batch_no"], digest, snap_json,
                     actor or "system", at, reason, at),
                )
                lock = dict(conn.execute(
                    "SELECT * FROM cert_sign_lock WHERE id=?", (cur.lastrowid,)).fetchone())
            else:
                conn.execute(
                    "UPDATE cert_sign_lock SET sign_digest=?, signed_snapshot_json=?, "
                    "lock_state='LOCKED', signed_by=?, signed_at=?, lock_reason=? WHERE id=?",
                    (digest, snap_json, actor or "system", at, reason, lock_row["id"]),
                )
                lock = dict(conn.execute(
                    "SELECT * FROM cert_sign_lock WHERE id=?", (lock_row["id"],)).fetchone())
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit("cure_cert", cert_id, "sign",
          f"{cert['cert_no']} 签发外发，落签后锁与 {len(bindings)} 条绑签附页",
          actor or "system")
    return cert_detail(cert_id)


# ---------------------------------------------------------------- 回拨闸（甲拒写 + 乙双写）

def request_rollback(cert_id: int, actor: str, *, reason: str = "",
                     session_id: str = "", request_id: str = "",
                     target_status: str = DRAFT_STATUS) -> dict:
    """签后回拨唯一闸口。

    已签发：同一 IMMEDIATE 事务内补齐/持有锁边、定格不可变快照、双写票+影子边，
    但绝不 UPDATE cure_cert；提交审计后抛 CertSignedLocked（HTTP 409，带全量凭证）。
    未签发：幂等返回 refused=False，不产生影子票。
    """
    reason = (reason or "").strip() or f"内勤申请将已签发签回拨为{target_status}"
    conn = connect()
    ticket: dict | None = None
    edge: dict | None = None
    lock: dict | None = None
    cert: dict | None = None
    reject_detail = ""
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM cure_cert WHERE id=?", (cert_id,)).fetchone()
        if not row:
            conn.rollback()
            raise ValueError("记录不存在")
        cert = dict(row)
        lock_row = conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
        ).fetchone()
        lock = dict(lock_row) if lock_row else None
        bindings = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_binding WHERE cert_id=? ORDER BY id", (cert_id,)
        ).fetchall()]
        is_signed = (
            cert.get("status") == SIGNED_STATUS
            or (lock is not None and lock.get("lock_state") == LOCK_STATE_LOCKED)
        )
        if not is_signed:
            conn.commit()
            return {"refused": False, "cert": cert, "lock": lock, "bindings": bindings}

        at = now_iso()
        if lock is None:
            # 正式态已是已签发但锁边缺失（例如走通用状态口签发）：闸口同事务补锁
            digest = cert_digest(cert)
            lock_snap = json.dumps(
                {"cert": cert, "bindings": bindings, "signed_at": at,
                 "signed_by": actor or "system", "reason": "回拨闸补锁"},
                ensure_ascii=False,
            )
            cur = conn.execute(
                "INSERT INTO cert_sign_lock(cert_id,cert_no,batch_no,sign_digest,"
                "signed_snapshot_json,lock_state,signed_by,signed_at,lock_reason,"
                "created_at) VALUES (?,?,?,?,?, 'LOCKED',?,?,?,?)",
                (cert_id, cert["cert_no"], cert["batch_no"], digest, lock_snap,
                 actor or "system", at, "回拨闸补锁", at),
            )
            lock = dict(conn.execute(
                "SELECT * FROM cert_sign_lock WHERE id=?", (cur.lastrowid,)).fetchone())

        snapshot = {
            "cert": cert,
            "lock": lock,
            "bindings": bindings,
            "attempt": {
                "reason": reason, "actor": actor or "system",
                "session_id": session_id, "request_id": request_id,
                "target_status": target_status, "at": at,
            },
        }
        snap_json = json.dumps(snapshot, ensure_ascii=False)
        ticket_no = f"RB-{cert['cert_no']}-{secrets.token_hex(6)}"
        edge_no = f"SE-{secrets.token_hex(8)}"
        reject_detail = (
            f"已签发硫化签 {cert['cert_no']} 已外发并签后锁定，禁止回拨{target_status}；"
            f"回改写口已拒（{CERT_LOCKED_CODE}）。申请原因：{reason}"
        )
        cur = conn.execute(
            "INSERT INTO cert_rollback_ticket(ticket_no,cert_id,cert_no,batch_no,"
            "target_status,intent,reason,reject_detail,actor,session_id,request_id,"
            "snapshot_json,formal_verdict,shadow_state,gate,track_a,track_b,code,"
            "created_at) VALUES (?,?,?,?,?, 'ROLLBACK_TO_DRAFT',?,?,?,?,?,?,"
            "'REJECTED','READONLY_ARCHIVE',?,?,?,?,?)",
            (ticket_no, cert_id, cert["cert_no"], cert.get("batch_no"), target_status,
             reason, reject_detail, actor or "system", session_id, request_id,
             snap_json, CERT_LOCK_GATE, TRACK_JIA_FORMAL, TRACK_YI_SHADOW,
             CERT_LOCKED_CODE, at),
        )
        ticket_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO cert_shadow_edge(edge_no,ticket_id,ticket_no,cert_id,cert_no,"
            "edge_kind,track,snapshot_json,edge_state,created_at) VALUES "
            "(?,?,?,?,?, 'ROLLBACK_INTENT', 'yi_shadow',?, 'READONLY_ARCHIVE',?)",
            (edge_no, ticket_id, ticket_no, cert_id, cert["cert_no"],
             snap_json, at),
        )
        ticket = dict(conn.execute(
            "SELECT * FROM cert_rollback_ticket WHERE id=?", (ticket_id,)).fetchone())
        edge = dict(conn.execute(
            "SELECT * FROM cert_shadow_edge WHERE edge_no=?", (edge_no,)).fetchone())
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    audit("cure_cert", cert_id, "cert_rollback_rejected",
          f"{cert['cert_no']} 回拨{target_status}被 {CERT_LOCK_GATE} 同事务拒写；"
          f"影子票 {ticket['ticket_no']}", actor or "system")
    payload = {
        "ok": False,
        "refused": True,
        "code": CERT_LOCKED_CODE,
        "error": reject_detail,
        "reason": reject_detail,
        "cert": get_cert(cert_id),
        "lock": lock,
        "ticket": ticket,
        "shadow_edge": edge,
        "gate": CERT_LOCK_GATE,
    }
    raise CertSignedLocked(reject_detail, payload=payload)


# ---------------------------------------------------------------- 签详情

def cert_detail(cert_id: int) -> dict[str, Any]:
    cert = get_cert(cert_id)
    if not cert:
        raise ValueError("记录不存在")
    with connect() as conn:
        lock_row = conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert_id,)
        ).fetchone()
        bindings = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_binding WHERE cert_id=? ORDER BY id", (cert_id,))]
        tickets = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_rollback_ticket WHERE cert_id=? ORDER BY id DESC",
            (cert_id,))]
        edges = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_shadow_edge WHERE cert_id=? ORDER BY id DESC",
            (cert_id,))]
    latest_rejection = None
    if tickets:
        t = tickets[0]
        latest_rejection = {
            "ticket_no": t["ticket_no"], "code": t["code"],
            "reason": t["reject_detail"] or t["reason"],
            "actor": t["actor"], "created_at": t["created_at"],
            "formal_verdict": t["formal_verdict"],
            "shadow_state": t["shadow_state"], "session_id": t["session_id"],
        }
    return {
        "cert": cert,
        "lock": dict(lock_row) if lock_row else None,
        "bindings": bindings,
        "latest_rejection": latest_rejection,
        "tickets": tickets,
        "shadow_edges": edges,
    }


# ---------------------------------------------------------------- 外发核验附页

def appendix(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        cert = _resolve_cert(conn, ref)
        if cert is None:
            lamp = _lamp(None, None, [], False, False)
            return {
                "ref": ref, "cert": None, "signed_cert": None,
                "formal_signed": False, "lock": None, "digest_match": False,
                "formal_matches_snapshot": False, "appendix": [],
                "shadow_tickets": [], "shadow_edges": [],
                "shadow_readonly": True, "read_track": "formal_signed_set",
                "lamp": lamp,
            }
        lock_row = conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert["id"],)
        ).fetchone()
        lock = dict(lock_row) if lock_row else None
        bindings = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_binding WHERE cert_id=? ORDER BY id", (cert["id"],))]
        tickets = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_rollback_ticket WHERE cert_id=? ORDER BY id DESC",
            (cert["id"],))]
        edges = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_shadow_edge WHERE cert_id=? ORDER BY id DESC",
            (cert["id"],))]
        attachments: list[dict] = []
        for b in bindings:
            src = None
            if b["bind_kind"] == "balance":
                r = conn.execute(
                    "SELECT bal_no,batch_no,gram_mm,status FROM balance_recheck "
                    "WHERE bal_no=?", (b["ref_no"],)).fetchone()
                src = dict(r) if r else None
            elif b["bind_kind"] == "uniformity":
                r = conn.execute(
                    "SELECT uni_no,batch_no,rfv,status FROM uniformity_check "
                    "WHERE uni_no=?", (b["ref_no"],)).fetchone()
                src = dict(r) if r else None
            att = dict(b)
            att["source"] = src
            att["source_status"] = src["status"] if src else None
            attachments.append(att)

    signed_cert = cert
    digest_match = False
    if lock:
        try:
            snap = json.loads(lock["signed_snapshot_json"])
            signed_cert = snap.get("cert") or cert
        except (ValueError, TypeError):
            signed_cert = cert
        digest_match = lock.get("sign_digest") == cert_digest(signed_cert)
    formal_match = _core(cert) == _core(signed_cert)
    lamp = _lamp(cert, lock, bindings, digest_match, formal_match)
    return {
        "ref": ref,
        "cert": cert,
        "signed_cert": signed_cert,
        "formal_signed": cert.get("status") == SIGNED_STATUS
        and lock is not None and formal_match,
        "lock": lock,
        "digest_match": digest_match,
        "formal_matches_snapshot": formal_match,
        "appendix": attachments,
        "shadow_tickets": tickets,
        "shadow_edges": edges,
        "shadow_readonly": True,
        "read_track": "formal_signed_set",
        "lamp": lamp,
    }


# ---------------------------------------------------------------- 跨表双写对账

def reconcile(cert_no: str) -> dict[str, Any]:
    with connect() as conn:
        cert = _resolve_cert(conn, cert_no)
        cno = cert["cert_no"] if cert else str(cert_no or "")
        locks = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_no=? ORDER BY id", (cno,))]
        tickets = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_rollback_ticket WHERE cert_no=? ORDER BY id", (cno,))]
        edges = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_shadow_edge WHERE cert_no=? ORDER BY id", (cno,))]
        bindings = [dict(r) for r in conn.execute(
            "SELECT * FROM cert_binding WHERE cert_no=? ORDER BY id", (cno,))]

    ticket_by_id = {t["id"]: t for t in tickets}
    dual_write_match = len(tickets) == len(edges)
    if dual_write_match:
        for e in edges:
            t = ticket_by_id.get(e["ticket_id"])
            if not t or e["ticket_no"] != t["ticket_no"] or e["cert_no"] != cno:
                dual_write_match = False
                break

    lock_present = len(locks) >= 1 and all(
        l.get("lock_state") == LOCK_STATE_LOCKED for l in locks
    )
    lock_matches_formal = False
    formal_intact = False
    if cert and lock_present:
        snap_core = None
        try:
            snap = json.loads(locks[0]["signed_snapshot_json"])
            snap_core = _core(snap.get("cert") or {})
        except (ValueError, TypeError):
            snap_core = None
        lock_matches_formal = (
            cert.get("status") == SIGNED_STATUS and _core(cert) == snap_core
        )
        formal_intact = lock_matches_formal

    bindings_intact = (
            all(b.get("state") == "BOUND" for b in bindings)
            and any(b.get("bind_kind") == "balance" for b in bindings)
    )
    accounts_match = (
            dual_write_match and lock_present and formal_intact and bindings_intact
    )
    issues: list[str] = []
    if not dual_write_match:
        issues.append("回改票与影子边跨表双写不匹配")
    if not lock_present:
        issues.append("已签锁缺失或未锁定")
    if not formal_intact:
        issues.append("正式签态与已签锁不一致（疑似签后回拨）")
    if not bindings_intact:
        issues.append("绑签附页存在解绑或缺失")
    verdict = (
        "账实相符：已签锁、回改票与回改影子边跨表双写一致"
        if accounts_match
        else "账实不符：" + "；".join(issues)
    )
    return {
        "cert_no": cno,
        "cert": cert,
        "lock": locks[0] if locks else None,
        "locks": locks,
        "tickets": tickets,
        "shadow_edges": edges,
        "bindings": bindings,
        "counts": {
            "locks": len(locks),
            "tickets": len(tickets),
            "edges": len(edges),
            "bound": sum(1 for b in bindings if b.get("state") == "BOUND"),
        },
        "dual_write_match": dual_write_match,
        "lock_present": lock_present,
        "lock_matches_formal": lock_matches_formal,
        "formal_intact": formal_intact,
        "bindings_intact": bindings_intact,
        "accounts_match": accounts_match,
        "verdict": verdict,
    }


# ---------------------------------------------------------------- 批号账实同源

def source_reconcile(batch_no: str) -> dict[str, Any]:
    with connect() as conn:
        batches = [dict(r) for r in conn.execute(
            "SELECT * FROM cure_batch WHERE batch_no=?", (batch_no,))]
        tables: dict[str, list[dict]] = {}
        for key, table in (
            ("curves", "press_curve"),
            ("rheos", "rheometer_point"),
            ("cools", "demold_cool"),
            ("unifys", "uniformity_check"),
            ("balances", "balance_recheck"),
            ("certs", "cure_cert"),
        ):
            tables[key] = [dict(r) for r in conn.execute(
                f"SELECT * FROM {table} WHERE batch_no=? ORDER BY id", (batch_no,))]
        mold_lots = sorted({b["mold_lot"] for b in batches})
        greens: list[dict] = []
        if mold_lots:
            ph = ",".join("?" for _ in mold_lots)
            greens = [dict(r) for r in conn.execute(
                f"SELECT * FROM green_tire WHERE mold_lot IN ({ph}) ORDER BY id",
                tuple(mold_lots),
            )]
    signed_certs = [c["cert_no"] for c in tables["certs"]
                    if c.get("status") == SIGNED_STATUS]
    same_source = bool(batches) and bool(tables["certs"]) and bool(signed_certs)
    return {
        "batch_no": batch_no,
        "mold_lots": mold_lots,
        "tables": {**tables, "greens": greens},
        "signed_certs": signed_certs,
        "same_source": same_source,
        "verdict": "账实同源：批号贯穿主链且出厂硫化签已签发" if same_source
        else "账实不同源：缺少硫化批或已签发出厂签",
    }


# ---------------------------------------------------------------- 动平衡绑签策略

def bind_balance(bal_id: int, cert_no: str, actor: str) -> dict:
    at = now_iso()
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        bal_row = conn.execute("SELECT * FROM balance_recheck WHERE id=?", (bal_id,)).fetchone()
        if not bal_row:
            conn.rollback()
            raise ValueError("动平衡记录不存在")
        bal = dict(bal_row)
        cert = _resolve_cert(conn, cert_no)
        if not cert:
            conn.rollback()
            raise ValueError("出厂硫化签不存在")
        existing = conn.execute(
            "SELECT * FROM cert_binding WHERE cert_id=? AND bind_kind='balance' "
            "AND ref_no=?", (cert["id"], bal["bal_no"])).fetchone()
        if existing:
            conn.execute(
                "UPDATE cert_binding SET state='BOUND', released_at=NULL, "
                "release_reason=NULL, bound_by=?, bound_at=? WHERE id=?",
                (actor or "system", at, existing["id"]),
            )
            b = dict(conn.execute(
                "SELECT * FROM cert_binding WHERE id=?", (existing["id"],)).fetchone())
        else:
            cur = conn.execute(
                "INSERT INTO cert_binding(cert_id,cert_no,bind_kind,ref_no,batch_no,"
                "state,bound_by,bound_at,created_at) VALUES "
                "(?,?, 'balance',?,?, 'BOUND',?,?,?)",
                (cert["id"], cert["cert_no"], bal["bal_no"], cert["batch_no"],
                 actor or "system", at, at),
            )
            b = dict(conn.execute(
                "SELECT * FROM cert_binding WHERE id=?", (cur.lastrowid,)).fetchone())
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit("cert_binding", b["id"], "bind_balance",
          f"动平衡 {b['ref_no']} 挂签 {b['cert_no']}", actor or "system")
    return b


def unbind_balance(bal_id: int, cert_no: str, actor: str, reason: str = "") -> dict:
    reason = (reason or "").strip() or "签后解绑申请"
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        bal_row = conn.execute("SELECT * FROM balance_recheck WHERE id=?", (bal_id,)).fetchone()
        if not bal_row:
            conn.rollback()
            raise ValueError("动平衡记录不存在")
        bal = dict(bal_row)
        cert = _resolve_cert(conn, cert_no)
        if not cert:
            conn.rollback()
            raise ValueError("出厂硫化签不存在")
        binding_row = conn.execute(
            "SELECT * FROM cert_binding WHERE cert_id=? AND bind_kind='balance' "
            "AND ref_no=?", (cert["id"], bal["bal_no"])).fetchone()
        lock_row = conn.execute(
            "SELECT * FROM cert_sign_lock WHERE cert_id=?", (cert["id"],)).fetchone()
        signed = (
            cert.get("status") == SIGNED_STATUS
            or (lock_row is not None and lock_row["lock_state"] == LOCK_STATE_LOCKED)
        )
        if signed:
            binding = dict(binding_row) if binding_row else None
            conn.commit()
            msg = (f"已签发硫化签 {cert['cert_no']} 签后锁定，动平衡挂签边禁止解绑"
                   f"（{CERT_LOCKED_CODE}）：{reason}")
            raise CertSignedLocked(msg, payload={
                "ok": False, "refused": True, "code": CERT_LOCKED_CODE,
                "error": msg, "reason": msg, "binding": binding,
                "cert_no": cert["cert_no"],
            })
        if not binding_row:
            conn.rollback()
            raise ValueError("动平衡绑签附页不存在")
        at = now_iso()
        conn.execute(
            "UPDATE cert_binding SET state='RELEASED', released_at=?, release_reason=? "
            "WHERE id=?", (at, reason, binding_row["id"]),
        )
        conn.commit()
        b = dict(conn.execute(
            "SELECT * FROM cert_binding WHERE id=?", (binding_row["id"],)).fetchone())
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit("cert_binding", b["id"], "unbind_balance",
          f"动平衡 {b['ref_no']} 与签 {b['cert_no']} 解绑：{reason}", actor or "system")
    return b


# ---------------------------------------------------------------- 列表读轨富化

def cert_list_view(row: dict) -> dict:
    with connect() as conn:
        lock = conn.execute(
            "SELECT lock_state FROM cert_sign_lock WHERE cert_id=?", (row["id"],)
        ).fetchone()
        ticket = conn.execute(
            "SELECT reject_detail, reason FROM cert_rollback_ticket "
            "WHERE cert_id=? ORDER BY id DESC LIMIT 1", (row["id"],)
        ).fetchone()
    return {
        "lock_state": lock["lock_state"] if lock else None,
        "reject_reason": (ticket["reject_detail"] or ticket["reason"]) if ticket else None,
    }


def balance_list_view(row: dict) -> dict:
    with connect() as conn:
        b = conn.execute(
            "SELECT * FROM cert_binding WHERE bind_kind='balance' AND ref_no=? "
            "ORDER BY id DESC LIMIT 1", (row["bal_no"],)
        ).fetchone()
        if not b:
            return {"cert_no": None, "binding_state": None,
                    "cert_lock_state": None, "signed": False}
        b = dict(b)
        lock = conn.execute(
            "SELECT lock_state FROM cert_sign_lock WHERE cert_id=?", (b["cert_id"],)
        ).fetchone()
        cert = conn.execute(
            "SELECT status FROM cure_cert WHERE id=?", (b["cert_id"],)
        ).fetchone()
    signed = (
        bool(cert and cert["status"] == SIGNED_STATUS)
        or bool(lock and lock["lock_state"] == LOCK_STATE_LOCKED)
    )
    return {
        "cert_no": b["cert_no"],
        "binding_state": b["state"],
        "cert_lock_state": lock["lock_state"] if lock else None,
        "signed": signed,
    }
