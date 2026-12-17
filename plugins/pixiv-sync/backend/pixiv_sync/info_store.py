"""信息待补的 SQLite 读写：待补元数据、unknown_works 与补齐后的字段更新。

与 RecheckStore 共用同一个 WorksDB 连接和锁。规则保持一致：
- 来源只有占位 URL 或没有可用 URL 时归为 lost 并清空 urls；
- 补齐元数据保留原 kind / done，不改动本地图片；
- unknown 转仅本地记录只写 lost 行，不删除本地图片。

传入 workspace 时每次操作按当前下载根取库（换根/关库后自动跟上）；为过渡兼容
仍接受直接传 WorksDB 的旧构造方式。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .source_repair import has_usable_urls


def _json_list(raw: Any) -> List[Any]:
    try:
        data = json.loads(raw or "[]")
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _texts(raw: Any) -> List[str]:
    return [str(item) for item in _json_list(raw) if str(item or "").strip()]


# Python `str.strip()` 认作空白的码点（SQLite 的 TRIM 默认只去 ASCII 空格）。
# 元数据预筛的候选必须是 Python 判定结果的超集，否则「仅由制表符、全角空格等
# 空白组成」的标题/作者名会被 SQL 提前漏掉。
_STRIP_WHITESPACE_SQL = " || ".join(
    f"char({cp})" for cp in (
        0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F, 0x20,
        0x85, 0xA0, 0x1680,
        0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007,
        0x2008, 0x2009, 0x200A,
        0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
    )
)


class InfoStore:
    def __init__(self, workspace: Any, lock) -> None:
        # workspace 可提供 .db()（TaskWorkspace）；旧调用直接传 WorksDB，保留兼容。
        self._workspace = workspace
        self._lock = lock

    def _db(self) -> Any:
        getter = getattr(self._workspace, "db", None)
        if callable(getter):
            return getter()
        return self._workspace

    def _conn(self) -> Any:
        return self._db().conn()

    def metadata_pending(self) -> List[Dict[str, Any]]:
        """来源可用但 title / user_name / tags 任一缺失的作品。

        SQL 先按「可能缺失」的条件缩小候选行（空白标题 / 空白作者名 / 没有
        work_tags 行），最终是否缺失仍由 Python 侧的 `_texts(tags_json)` 与
        `tag_count` 精确判定，返回结构不变。
        """
        sql = (
            "SELECT w.id, w.title, w.user_name, w.tags_json, w.done,"
            " (SELECT COUNT(*) FROM work_tags wt WHERE wt.work_id=w.id)"
            " FROM works w WHERE w.source_state='available'"
            " AND (TRIM(COALESCE(w.title, ''), {ws})=''"
            " OR TRIM(COALESCE(w.user_name, ''), {ws})=''"
            " OR NOT EXISTS(SELECT 1 FROM work_tags wt WHERE wt.work_id=w.id))"
            " ORDER BY w.id"
        ).format(ws=_STRIP_WHITESPACE_SQL)
        with self._lock:
            conn = self._conn()
            rows = conn.execute(sql).fetchall()
        out: List[Dict[str, Any]] = []
        for iid, title, user_name, tags_json, done, tag_count in rows:
            missing: List[str] = []
            if not str(title or "").strip():
                missing.append("title")
            if not str(user_name or "").strip():
                missing.append("user_name")
            if not _texts(tags_json) and not int(tag_count or 0):
                missing.append("tags")
            if missing:
                out.append({
                    "id": int(iid),
                    "title": str(title or ""),
                    "user_name": str(user_name or ""),
                    "missing": missing,
                    "done": bool(done),
                })
        return out

    def list_unknown(self) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._conn()
            rows = conn.execute(
                "SELECT id, reason, detected_at FROM unknown_works ORDER BY id"
            ).fetchall()
        return [
            {
                "id": int(iid),
                "reason": str(reason or ""),
                "detected_at": int(detected_at or 0),
            }
            for iid, reason, detected_at in rows
        ]

    def fill_metadata(self, iid: int, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """用详情更新一件作品的元数据与来源；保留 kind / done。

        返回 None 表示作品已不在清单中；否则返回合并后的结果
        `{"state": source_state, "missing": [缺失字段]}`。缺失字段按合并后的值判定
        （详情里为空的字段会回退旧值），供调用方区分「已补齐」与「仍缺字段」。
        """
        iid = int(iid)
        with self._lock:
            conn = self._conn()
            row = conn.execute(
                "SELECT type, title, page_count, create_date, user_id, user_name,"
                " urls, tags_json FROM works WHERE id=?",
                (iid,),
            ).fetchone()
            if row is None:
                return None
            old_type, old_title, old_pages, old_date, old_uid, old_uname, _old_urls, old_tags_json = row
            user = item.get("user") or {}
            uid = int(user.get("id") or 0) or int(old_uid or 0)
            uname = str(user.get("name") or "").strip() or str(old_uname or "")
            title = str(item.get("title") or "").strip() or str(old_title or "")
            work_type = str(item.get("type") or "").strip() or str(old_type or "")
            page_count = int(item.get("page_count") or 0) or int(old_pages or 1)
            create_date = item.get("create_date") or old_date
            tags = [str(t) for t in (item.get("tags") or []) if str(t).strip()]
            if not tags:
                tags = _texts(old_tags_json)
            urls = [str(u) for u in (item.get("urls") or []) if str(u or "").strip()]
            state = "available" if has_usable_urls(urls) else "lost"
            if state == "lost":
                urls = []
            missing: List[str] = []
            if not title.strip():
                missing.append("title")
            if not uname.strip():
                missing.append("user_name")
            if not tags:
                missing.append("tags")
            try:
                conn.execute("BEGIN")
                conn.execute(
                    "UPDATE works SET type=?, title=?, page_count=?, create_date=?,"
                    " user_id=?, user_name=?, urls=?, tags_json=?, source_state=?"
                    " WHERE id=?",
                    (
                        work_type, title, page_count, create_date,
                        uid, uname, json.dumps(urls, ensure_ascii=False),
                        json.dumps(tags, ensure_ascii=False), state, iid,
                    ),
                )
                conn.execute("DELETE FROM work_tags WHERE work_id=?", (iid,))
                for name in tags:
                    conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", (name,))
                    tag_row = conn.execute(
                        "SELECT id FROM tags WHERE name=?", (name,)
                    ).fetchone()
                    if tag_row:
                        conn.execute(
                            "INSERT OR IGNORE INTO work_tags(work_id, tag_id) VALUES (?,?)",
                            (iid, tag_row[0]),
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {"state": state, "missing": missing}

    def set_author(self, user_id: int, name: str, state: str = "active") -> None:
        if not user_id:
            return
        clean = str(name or "").strip()
        with self._lock:
            conn = self._conn()
            if clean:
                conn.execute(
                    "INSERT INTO authors(user_id, name, state) VALUES(?,?,?)"
                    " ON CONFLICT(user_id) DO UPDATE SET"
                    " name=excluded.name,"
                    " state=CASE WHEN excluded.state='active' THEN authors.state"
                    " ELSE excluded.state END",
                    (int(user_id), clean, state),
                )
            else:
                # 空名不覆盖已有作者名：已有行只更新 state，缺失行插入空名占位。
                conn.execute(
                    "INSERT INTO authors(user_id, name, state) VALUES(?,?,?)"
                    " ON CONFLICT(user_id) DO UPDATE SET"
                    " state=CASE WHEN excluded.state='active' THEN authors.state"
                    " ELSE excluded.state END",
                    (int(user_id), "", state),
                )
            conn.commit()

    def mark_lost(self, iid: int) -> bool:
        with self._lock:
            conn = self._conn()
            cur = conn.execute(
                "UPDATE works SET source_state='lost', urls='[]' WHERE id=?",
                (int(iid),),
            )
            conn.commit()
            return cur.rowcount > 0

    def unknown_to_local(self, iid: int) -> Optional[Dict[str, Any]]:
        """把一条 unknown 记录落成仅本地（lost）行，保留已有行的其他字段。"""
        iid = int(iid)
        with self._lock:
            conn = self._conn()
            unknown = conn.execute(
                "SELECT reason FROM unknown_works WHERE id=?", (iid,)
            ).fetchone()
            if unknown is None:
                return None
            row = conn.execute(
                "SELECT kind FROM works WHERE id=?", (iid,)
            ).fetchone()
            try:
                conn.execute("BEGIN")
                if row is not None:
                    kind = str(row[0] or "manual")
                    conn.execute(
                        "UPDATE works SET source_state='lost', urls='[]' WHERE id=?",
                        (iid,),
                    )
                else:
                    kind = "manual"
                    conn.execute(
                        "INSERT INTO works"
                        " (id, kind, type, title, page_count, create_date,"
                        "  user_id, user_name, urls, tags_json, done, source_state)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, "manual", "illust", "", 1, None, 0, "", "[]", "[]", 1, "lost"),
                    )
                conn.execute("DELETE FROM unknown_works WHERE id=?", (iid,))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {"id": iid, "kind": kind, "source_state": "lost"}
