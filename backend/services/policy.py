# -*- coding: utf-8 -*-
from __future__ import annotations

ALLOWED = {
    'green_tire': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'cure_batch': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'press_curve': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'rheometer_point': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'demold_cool': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'uniformity_check': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'balance_recheck': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
    'cure_cert': ['升温中', '失败', '已完成', '已封', '已签发', '待开', '待染', '待测', '未封', '未干', '未测', '未记', '正式', '草稿', '试压', '试排', '试灰', '试酸', '进行中', '降温中'],
}

# ===== TC10 规程：出厂硫化签签后锁（ tirecure-10 ） =====
SIGNED_STATUS = '已签发'
DRAFT_STATUS = '草稿'
CERT_LOCKED_CODE = 'CERT_SIGNED_LOCKED'
CERT_LOCK_GATE = 'cert_signed_lock_gate'
TRACK_JIA_FORMAL = 'jia_formal_gate'        # 甲边：正式写口同事务拒写、锁签章边
TRACK_YI_SHADOW = 'yi_shadow_dual_write'    # 乙边：不可变快照旁路双写影子票
SHADOW_ARCHIVED = 'READONLY_ARCHIVE'
LOCK_STATE_LOCKED = 'LOCKED'


class CertSignedLocked(ValueError):
    """已签发硫化签签后锁定：任何回拨草稿/签后解绑的正式写口一律拒。

    payload 即 HTTP 409 响应体（含拒因、正式签、锁边、影子票）。
    """

    def __init__(self, message: str, *, payload: dict | None = None,
                 code: str = CERT_LOCKED_CODE, http_status: int = 409):
        super().__init__(message)
        self.code = code
        self.reason = message
        self.payload = payload or {"error": message, "code": code}
        self.http_status = http_status


def validate_status(table: str, status: str) -> None:
    allowed = ALLOWED.get(table)
    if allowed is None:
        return
    if status not in allowed:
        raise ValueError(f"状态不允许: {status}")


def transition_note(table: str, old: str, new: str) -> str:
    return f"{table} {old} -> {new}"


def guard_cert_transition(old_status: str, new_status: str) -> None:
    """出厂硫化签状态机硬门：已签发只许保持已签发，禁止回拨草稿/任何降级。"""
    if str(old_status) == SIGNED_STATUS and str(new_status) != SIGNED_STATUS:
        raise CertSignedLocked(
            f"已签发硫化签签后锁定，禁止回改「{new_status}」；回改写口须拒"
        )


def policy_bundle() -> dict:
    return {
        "product": 'cc-tirecure-lab',
        "title": '轮胎硫化台',
        "chain": '生胎入模 → 硫化批 → 温压曲线 → 硫变仪读点 → 出模冷却 → 均匀性测 → 动平衡复检 → 出厂硫化签',
        "forbid": 'F0累计/装罐/铅封/窑火硬度/试块破型/游丝等时/层压抽真空/鞣制灰碱',
        "tables": list(ALLOWED.keys()),
        "tc10_signed_lock": {
            "rule": "出厂硫化签一经签发并外发即落签后锁；已签发禁回改草稿，回改写口同事务拒写",
            "code": CERT_LOCKED_CODE,
            "http_status": 409,
            "formal_track": "甲边：拒写正式态 + 锁住 cert_sign_lock 签章边",
            "shadow_track": "乙边：回改意图进不可变快照，双写 cert_rollback_ticket/cert_shadow_edge，沉只读归档",
            "read_track": "外发核验/升正核验只读 formal_signed_set（已签锁快照），影子票不进正式读轨",
            "binding_rule": "动平衡挂签/均匀席附页签后保持 BOUND，签后解绑写口同闸拒",
        },
    }
