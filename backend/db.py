# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("TIRECURE_DATA") or "/data")
DB_PATH = DATA / "tirecure.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS green_tire(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mold_lot TEXT NOT NULL,
  sku TEXT NOT NULL,
  blank_kg REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cure_batch(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_no TEXT NOT NULL,
  mold_lot TEXT NOT NULL,
  charge_pcs REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS press_curve(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  curve_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  peak_c REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS rheometer_point(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rheo_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  tc90_s REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS demold_cool(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cool_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  exit_c REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS uniformity_check(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uni_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  rfv REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS balance_recheck(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bal_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  gram_mm REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cure_cert(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cert_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  sign_grade REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
-- ===== TC10：签后锁 / 绑签附页 / 回改影子双轨 =====
-- 已签锁边（正式轨）：一张已签发签恰有一条 LOCKED 锁边，内含签发瞬间不可变快照与摘要
CREATE TABLE IF NOT EXISTS cert_sign_lock(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cert_id INTEGER NOT NULL UNIQUE,
  cert_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  sign_digest TEXT NOT NULL,
  signed_snapshot_json TEXT NOT NULL,
  lock_state TEXT NOT NULL DEFAULT 'LOCKED',
  signed_by TEXT,
  signed_at TEXT NOT NULL,
  lock_reason TEXT,
  created_at TEXT NOT NULL
);
-- 绑签附页边：动平衡/均匀席等附页与签的挂接关系；签后只许 BOUND，解绑写口必拒
CREATE TABLE IF NOT EXISTS cert_binding(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cert_id INTEGER NOT NULL,
  cert_no TEXT NOT NULL,
  bind_kind TEXT NOT NULL,
  ref_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'BOUND',
  bound_by TEXT,
  bound_at TEXT,
  released_at TEXT,
  release_reason TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(cert_id, bind_kind, ref_no)
);
-- 回改意图票（影子轨·第一写）：每次签后回拨尝试一张不可变快照票，正式裁决 REJECTED
CREATE TABLE IF NOT EXISTS cert_rollback_ticket(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_no TEXT NOT NULL UNIQUE,
  cert_id INTEGER NOT NULL,
  cert_no TEXT NOT NULL,
  batch_no TEXT,
  target_status TEXT NOT NULL,
  intent TEXT NOT NULL,
  reason TEXT,
  reject_detail TEXT,
  actor TEXT,
  session_id TEXT,
  request_id TEXT,
  snapshot_json TEXT NOT NULL,
  formal_verdict TEXT NOT NULL,
  shadow_state TEXT NOT NULL,
  gate TEXT NOT NULL,
  track_a TEXT NOT NULL,
  track_b TEXT NOT NULL,
  code TEXT NOT NULL,
  created_at TEXT NOT NULL
);
-- 回改影子边（影子轨·第二写）：与票同事务 1:1 双写，沉只读归档，不进正式读轨
CREATE TABLE IF NOT EXISTS cert_shadow_edge(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  edge_no TEXT NOT NULL UNIQUE,
  ticket_id INTEGER NOT NULL,
  ticket_no TEXT NOT NULL,
  cert_id INTEGER NOT NULL,
  cert_no TEXT NOT NULL,
  edge_kind TEXT NOT NULL,
  track TEXT NOT NULL,
  snapshot_json TEXT NOT NULL,
  edge_state TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    # 争用双请求/多线程抢回拨时，写锁等待而不是立刻 database is locked
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
