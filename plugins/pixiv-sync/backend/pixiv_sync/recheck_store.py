"""重校验使用的 SQLite 写入器。

重校验会补录「本地有真图但清单没有」的作品、把占位图收进 unavailable，并维护
作者别名/归档状态。这些 SQL 与既有 `WorksDB` 共用同一个连接和可重入锁，但单独
成类，避免把清单读写主文件继续撑大。

构造只保存取库入口（workspace 的 `db()` 或兼容传入的 `WorksDB` 实例），不打开
连接、不写库：切换下载根后每次操作都会落到当前根的库上，插件加载也不会因损坏
数据而失败。旧库的占位来源修理改为显式调用 `repair_placeholder_sources()`。
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from typing import Any, Callable, Dict, Optional, Tuple

from .source_repair import has_usable_urls, normalize_urls

log = logging.getLogger(__name__)

_WORK_COLUMNS = (
    "id, kind, type, title, page_count, create_date, user_id,"
    " user_name, urls, tags_json, done, source_state"
)


class RecheckStore:
    def __init__(self, workspace: Any, lock) -> None:
        self._lock = lock
        db_getter = getattr(workspace, "db", None)
        self._get_db: Callable[[], Any]
        if callable(db_getter):
            self._get_db = db_getter
        elif hasattr(workspace, "conn"):
            # 过渡兼容：旧装配直接传 WorksDB 实例。
            db = workspace

            def _legacy_db() -> Any:
                return db

            self._get_db = _legacy_db
        else:
            raise TypeError("RecheckStore 需要 workspace（有 .db()）或 WorksDB 实例")

    def repair_placeholder_sources(self) -> int:
        """旧数据修理：已标 available 但只有占位 URL（或没有可用 URL）的改记 lost。

        幂等：首次完成后在 `meta` 记下 `source_repair_v1`，后续调用直接返回 0。
        失败只记 warning 并回滚，不影响调用方（插件加载等）。返回本次改写的行数。
        """
        try:
            conn = self._get_db().conn()
        except Exception as e:
            log.warning(f"[pixiv-sync] 打开清单库失败，跳过占位来源修理: {e}")
            return 0
        with self._lock:
            try:
                marker = conn.execute(
                    "SELECT value FROM meta WHERE key='source_repair_v1'"
                ).fetchone()
                if marker:
                    return 0
                rows = conn.execute(
                    "SELECT id, urls FROM works WHERE source_state='available'"
                ).fetchall()
                changed = 0
                for iid, raw_urls in rows:
                    try:
                        urls = json.loads(raw_urls or "[]")
                    except Exception:
                        urls = []
                    if not has_usable_urls(urls):
                        conn.execute(
                            "UPDATE works SET source_state='lost', urls='[]' WHERE id=?",
                            (int(iid),),
                        )
                        changed += 1
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('source_repair_v1', ?)",
                    (str(changed),),
                )
                conn.commit()
                if changed:
                    log.info(f"[pixiv-sync] 占位来源修理：{changed} 件改为 lost")
                return changed
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    pass
                log.warning(f"[pixiv-sync] 占位来源修理失败: {e}")
                return 0

    # ---------- 读 ----------

    def _row_to_work(self, row: tuple) -> Dict[str, Any]:
        return {
            "id": int(row[0]), "kind": row[1], "type": row[2] or "",
            "title": row[3] or "", "page_count": int(row[4] or 1),
            "create_date": row[5], "user_id": int(row[6] or 0),
            "user_name": row[7] or "",
            "urls": normalize_urls(self._parse_urls(row[8])),
            "tags_json": row[9] or "[]", "done": bool(row[10]),
            "source_state": row[11] or "available",
        }

    @staticmethod
    def _parse_urls(raw: Any) -> Any:
        try:
            return json.loads(raw or "[]")
        except Exception:
            return []

    def list_works(self) -> Dict[int, Dict[str, Any]]:
        conn = self._get_db().conn()
        with self._lock:
            rows = conn.execute(f"SELECT {_WORK_COLUMNS} FROM works").fetchall()
        out: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            item = self._row_to_work(row)
            out[int(item["id"])] = item
        return out

    def get_work(self, iid: int) -> Optional[Dict[str, Any]]:
        conn = self._get_db().conn()
        with self._lock:
            row = conn.execute(
                f"SELECT {_WORK_COLUMNS} FROM works WHERE id=?", (int(iid),)
            ).fetchone()
        return self._row_to_work(row) if row is not None else None

    def author_aliases(self) -> Dict[str, int]:
        conn = self._get_db().conn()
        with self._lock:
            rows = conn.execute("SELECT alias, user_id FROM author_aliases").fetchall()
        return {str(alias): int(uid) for alias, uid in rows}

    def authors(self) -> Dict[int, Dict[str, str]]:
        conn = self._get_db().conn()
        with self._lock:
            rows = conn.execute("SELECT user_id, name, state FROM authors").fetchall()
        return {
            int(uid): {"name": str(name or ""), "state": str(state or "active")}
            for uid, name, state in rows
        }

    def resolve_author(self, directory: str, aliases: Dict[str, int],
                       authors: Dict[int, Dict[str, str]], artist_names: Dict[str, int],
                       dir_authors: Dict[str, Counter]) -> Tuple[int, str, str]:
        """旧目录/旧名字 → user_id：别名优先，再看当前名字缓存与同目录 DB 作者。"""
        uid = 0
        if directory:
            uid = int(aliases.get(directory) or 0)
            if not uid:
                uid = int(artist_names.get(directory) or 0)
            if not uid:
                counts = dir_authors.get(directory)
                if counts:
                    (candidate, _name), _n = counts.most_common(1)[0]
                    uid = int(candidate)
        if not uid:
            return 0, "", "unknown"
        info = authors.get(uid) or {}
        name = info.get("name") or ""
        state = info.get("state") or "active"
        if not name:
            for candidate_name, candidate_uid in artist_names.items():
                if candidate_uid == uid:
                    name = candidate_name
                    break
        if not name:
            counts = dir_authors.get(directory) if directory else None
            if counts:
                for (candidate, candidate_name), _n in counts.most_common():
                    if candidate == uid and candidate_name:
                        name = candidate_name
                        break
        return uid, name, state

    # ---------- 写 ----------

    def manual_counts(self) -> Dict[str, int]:
        """manual 按来源/完成状态的计数，供状态面板拆分两个框。"""
        conn = self._get_db().conn()
        with self._lock:
            rows = conn.execute(
                "SELECT source_state, done, COUNT(*) FROM works"
                " WHERE kind='manual' GROUP BY source_state, done"
            ).fetchall()
        out = {"available_total": 0, "available_done": 0, "lost_total": 0}
        for source, done, count in rows:
            if str(source) == "available":
                out["available_total"] += int(count)
                if int(done or 0):
                    out["available_done"] += int(count)
            elif str(source) == "lost":
                out["lost_total"] += int(count)
        return out

    def set_author(self, user_id: int, name: str, state: str = "active") -> None:
        if not user_id:
            return
        text = str(name or "").strip()
        conn = self._get_db().conn()
        with self._lock:
            if text:
                conn.execute(
                    "INSERT INTO authors(user_id, name, state) VALUES(?,?,?)"
                    " ON CONFLICT(user_id) DO UPDATE SET"
                    " name=excluded.name,"
                    " state=CASE WHEN excluded.state='active' THEN authors.state"
                    " ELSE excluded.state END",
                    (int(user_id), text, state),
                )
            else:
                # 空名不覆盖已有作者名（与清单写入的 `_remember_authors` 同口径）。
                conn.execute(
                    "INSERT INTO authors(user_id, name, state) VALUES(?, '', ?)"
                    " ON CONFLICT(user_id) DO UPDATE SET"
                    " state=CASE WHEN excluded.state='active' THEN authors.state"
                    " ELSE excluded.state END",
                    (int(user_id), state),
                )
            conn.commit()

    def set_alias(self, alias: str, user_id: int) -> None:
        alias = str(alias or "").strip()
        if not alias or not user_id:
            return
        conn = self._get_db().conn()
        with self._lock:
            conn.execute(
                "INSERT OR REPLACE INTO author_aliases(alias, user_id) VALUES(?,?)",
                (alias, int(user_id)),
            )
            conn.commit()

    def upsert_work(self, kind: str, item: Dict[str, Any],
                    source_state: str = "available") -> int:
        """写入/替换一件作品并重建它的标签关联。"""
        iid = int(item["id"])
        user = item.get("user") or {}
        tags = [str(t) for t in (item.get("tags") or []) if str(t).strip()]
        urls = normalize_urls(item.get("urls"))
        if source_state == "available" and not has_usable_urls(urls):
            source_state = "lost"
            urls = []
        conn = self._get_db().conn()
        with self._lock:
            try:
                conn.execute("BEGIN")
                conn.execute("DELETE FROM work_tags WHERE work_id=?", (iid,))
                conn.execute(
                    "INSERT OR REPLACE INTO works"
                    " (id, kind, type, title, page_count, create_date,"
                    "  user_id, user_name, urls, tags_json, done, source_state)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        iid, kind, item.get("type"),
                        str(item.get("title") or ""),
                        int(item.get("page_count") or 1),
                        item.get("create_date"),
                        int(user.get("id") or 0),
                        str(user.get("name") or ""),
                        json.dumps(urls, ensure_ascii=False),
                        json.dumps(tags, ensure_ascii=False),
                        1 if item.get("done", True) else 0,
                        source_state,
                    ),
                )
                for name in tags:
                    conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", (name,))
                    row = conn.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
                    if row:
                        conn.execute(
                            "INSERT OR IGNORE INTO work_tags(work_id, tag_id) VALUES (?,?)",
                            (iid, row[0]),
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return iid

    def delete_work(self, iid: int) -> None:
        conn = self._get_db().conn()
        with self._lock:
            try:
                conn.execute("BEGIN")
                conn.execute("DELETE FROM work_tags WHERE work_id=?", (int(iid),))
                conn.execute("DELETE FROM works WHERE id=?", (int(iid),))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def add_unavailable(self, iid: int, reason: str, *, user_id: int = 0,
                        user_name: str = "", title: str = "",
                        source_url: str = "") -> None:
        conn = self._get_db().conn()
        with self._lock:
            conn.execute(
                "INSERT OR REPLACE INTO unavailable"
                " (id, reason, user_id, user_name, title, source_url, detected_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (int(iid), str(reason or ""), int(user_id or 0), str(user_name or ""),
                 str(title or ""), str(source_url or ""), int(time.time())),
            )
            conn.commit()

    def add_unknown(self, iid: int, reason: str) -> None:
        conn = self._get_db().conn()
        with self._lock:
            conn.execute(
                "INSERT OR REPLACE INTO unknown_works(id, reason, detected_at)"
                " VALUES (?,?,?)",
                (int(iid), str(reason or ""), int(time.time())),
            )
            conn.commit()
