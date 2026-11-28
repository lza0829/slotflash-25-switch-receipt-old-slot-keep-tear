from __future__ import annotations
import sqlite3
from contextlib import contextmanager

from app import config

# 进程内已建表的库路径集合，避免每个写入口都重复执行一次 DDL（慢盘下代价显著）。
_SCHEMA_READY: set[str] = set()


def connect() -> sqlite3.Connection:
    # 经 config 模块动态读取，便于测试期切换库路径；生产中该值进程内不变。
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # 写者持锁期间，并发读者/写者最多等 30s 而非立即抛 database is locked。
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute(f"PRAGMA synchronous = {config.SYNC_MODE}")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    key = str(config.DB_PATH)
    if key in _SCHEMA_READY:
        return
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS firmwares (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          version TEXT NOT NULL,
          digest TEXT NOT NULL,
          verify_state TEXT NOT NULL,
          size_kb INTEGER NOT NULL DEFAULT 0,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active_slot TEXT NOT NULL,
          watchdog_sec INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE IF NOT EXISTS slots (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          role TEXT NOT NULL,
          firmware_id INTEGER,
          write_state TEXT NOT NULL,
          boot_color TEXT NOT NULL DEFAULT '灰',
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id),
          UNIQUE(board_id, slot_key)
        );
        CREATE TABLE IF NOT EXISTS flash_orders (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          target_slot TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          note TEXT,
          created_at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id)
        );
        CREATE TABLE IF NOT EXISTS boot_chain (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          pending_slot TEXT,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS rollback_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          hold_sec INTEGER NOT NULL DEFAULT 20
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        -- 切槽回执：每次切槽（含回滚）的唯一权威记录。读侧「旧槽包是否仍挂」
        -- 只允许从本回执 + 未清缺口 + 槽写态重放，禁止只看 slots.firmware_id 字面量。
        CREATE TABLE IF NOT EXISTS switch_receipts (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          from_slot TEXT NOT NULL,
          to_slot TEXT NOT NULL,
          to_firmware_id INTEGER NOT NULL,
          old_firmware_id INTEGER,
          retention_policy TEXT NOT NULL,
          old_slot_retained INTEGER NOT NULL,
          outcome TEXT NOT NULL,
          at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        -- 未清缺口账：保旧做法下，切后旧槽仍挂包必须同事务落一条可核缺口；
        -- 关闭前探活不得放行。部分唯一索引保证每板每槽至多一条「未关」缺口，杜绝双挂双账。
        CREATE TABLE IF NOT EXISTS retention_gaps (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          receipt_id INTEGER NOT NULL,
          state TEXT NOT NULL,
          opened_at TEXT NOT NULL,
          closed_at TEXT,
          close_note TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(receipt_id) REFERENCES switch_receipts(id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_gap_open_once
          ON retention_gaps(board_id, slot_key) WHERE state = '未关';
        """
    )
    _SCHEMA_READY.add(key)
