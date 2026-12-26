"""清单库（works.db）的建表与增量迁移。

单独成模块只为把 `WorksDB.conn()` 的初始化从连接管理里拆出：建表语句是惰性的，
只在第一次取连接时执行一次，旧库缺列时在这里就地补列。
"""

from __future__ import annotations

import sqlite3


def ensure_schema(conn: sqlite3.Connection) -> None:
    """建表、补上旧库缺少的 source_state 列并提交。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tags ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS works ("
        " id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " title TEXT, type TEXT, page_count INTEGER, create_date TEXT,"
        " user_id INTEGER, user_name TEXT,"
        " urls TEXT, tags_json TEXT,"
        " done INTEGER DEFAULT 0,"
        " source_state TEXT NOT NULL DEFAULT 'available')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS work_tags ("
        " work_id INTEGER, tag_id INTEGER, PRIMARY KEY(work_id, tag_id))"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS authors ("
        " user_id INTEGER PRIMARY KEY, name TEXT,"
        " state TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS author_aliases ("
        " alias TEXT PRIMARY KEY, user_id INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS unavailable ("
        " id INTEGER PRIMARY KEY, reason TEXT,"
        " user_id INTEGER, user_name TEXT, title TEXT,"
        " source_url TEXT, detected_at INTEGER)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS unknown_works ("
        " id INTEGER PRIMARY KEY, reason TEXT, detected_at INTEGER)"
    )
    # 旧库没有 source_state：就地补列，已有行默认视为有来源。
    work_cols = {row[1] for row in conn.execute("PRAGMA table_info(works)")}
    if "source_state" not in work_cols:
        conn.execute(
            "ALTER TABLE works ADD COLUMN source_state"
            " TEXT NOT NULL DEFAULT 'available'"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_works_kind_done ON works(kind, done)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name)")
    conn.commit()
