"""待下载清单 SQLite 存储（works.db）。

表：works（待下载作品）/ tags / work_tags / meta（扫描断点）。
跨线程共享连接，写操作统一由外部传入的锁保护。
另提供「本地页数 vs 清单 page_count」的完整性判据（incomplete_ids / importable_ids）。
"""

import json
import logging
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, Dict, List, Optional, Set, Tuple

from . import db_schema
from .source_repair import has_usable_urls, normalize_urls
from .store import expected_pages

log = logging.getLogger(__name__)

def _item_to_work_value(item: Dict[str, Any]) -> tuple:
    """item dict → works 行（除 id/kind 外的剩余列，含 source_state）。"""
    user = item.get("user") or {}
    urls = normalize_urls(item.get("urls"))
    source_state = "available" if has_usable_urls(urls) else "lost"
    if source_state == "lost":
        urls = []
    return (
        item.get("type"),
        str(item.get("title") or ""),
        int(item.get("page_count") or 1),
        item.get("create_date"),
        int(user.get("id") or 0),
        str(user.get("name") or ""),
        json.dumps(urls, ensure_ascii=False),
        json.dumps(item.get("tags") or [], ensure_ascii=False),
        1 if item.get("done") else 0,
        source_state,
    )


def _work_to_item(row: tuple, tags: List[str]) -> Dict[str, Any]:
    """works 行 → item dict（与旧格式兼容）。"""
    (wid, wtype, title, page_count, create_date, uid, uname, urls_json, tags_json, done) = row
    return {
        "id": wid,
        "type": wtype,
        "title": title,
        "page_count": page_count,
        "create_date": create_date,
        "user": {"id": uid, "name": uname},
        "urls": json.loads(urls_json or "[]"),
        "tags": tags or json.loads(tags_json or "[]"),
        "done": bool(done),
    }


def _insert_work_row(conn: sqlite3.Connection, kind: str, item: Dict[str, Any]) -> int | None:
    """在已开启的事务里插入/更新一个 works 行及其标签；返回作品 id。"""
    try:
        wid = int(item["id"])
    except (KeyError, TypeError, ValueError):
        return None
    conn.execute(
        "INSERT OR REPLACE INTO works"
        " (id, kind, type, title, page_count, create_date, user_id, user_name, urls, tags_json, done, source_state)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (wid, kind, *_item_to_work_value(item)),
    )
    for tname in item.get("tags") or []:
        tname = str(tname)
        conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", (tname,))
        row = conn.execute("SELECT id FROM tags WHERE name=?", (tname,)).fetchone()
        if row:
            conn.execute(
                "INSERT OR IGNORE INTO work_tags(work_id, tag_id) VALUES (?,?)",
                (wid, row[0]),
            )
    return wid


def _remember_authors(conn: sqlite3.Connection, items: List[Dict[str, Any]]) -> None:
    """用本批 API 作者名顺手更新 authors/works；不另扫作者详情，保留归档状态。"""
    names: Dict[int, str] = {}
    for item in items:
        user = item.get("user") or {}
        try:
            uid = int(user.get("id") or 0)
        except (TypeError, ValueError):
            continue
        name = str(user.get("name") or "").strip()
        if uid and name:
            names[uid] = name
    for uid, name in names.items():
        row = conn.execute("SELECT name FROM authors WHERE user_id=?", (uid,)).fetchone()
        changed = False
        if row is None:
            conn.execute(
                "INSERT INTO authors(user_id, name, state) VALUES(?,?, 'active')",
                (uid, name),
            )
            changed = True
        elif str(row[0] or "") != name:
            conn.execute("UPDATE authors SET name=? WHERE user_id=?", (name, uid))
            changed = True
        if changed:
            conn.execute(
                "UPDATE works SET user_name=? WHERE user_id=?"
                " AND (user_name IS NULL OR user_name<>?)",
                (name, uid, name),
            )


def _save_scan(conn: sqlite3.Connection, kind: str, scan: Optional[dict]) -> None:
    if scan is not None:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)",
            (f"scan_{kind}", json.dumps(scan, ensure_ascii=False)),
        )



class WorksDB:
    def __init__(self, path: Path, lock: RLock):
        self._path = path
        self._lock = lock
        self._conn: Optional[sqlite3.Connection] = None

    def conn(self) -> sqlite3.Connection:
        """懒连接（首次使用才建库），与调用方共享锁。"""
        if self._conn is None:
            with self._lock:
                if self._conn is None:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    conn = sqlite3.connect(str(self._path), check_same_thread=False)
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA busy_timeout=5000")
                    db_schema.ensure_schema(conn)
                    self._conn = conn
        return self._conn

    def close(self):
        """切换下载目录/插件卸载时释放 SQLite 连接。"""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    # ---------- 清单读写 ----------

    def save_pending(self, kind: str, items: List[Dict[str, Any]], scan: Optional[dict] = None):
        """把 kind 的清单整体写入 SQLite（事务内替换）。scan=None 时不改断点。"""
        conn = self.conn()
        with self._lock:
            try:
                conn.execute("BEGIN")
                # works 没有 FK CASCADE，先清掉 work_tags，避免同 id 作品留下旧标签。
                conn.execute(
                    "DELETE FROM work_tags WHERE work_id IN"
                    " (SELECT id FROM works WHERE kind=?)",
                    (kind,),
                )
                conn.execute("DELETE FROM works WHERE kind=?", (kind,))
                for item in items:
                    _insert_work_row(conn, kind, item)
                _remember_authors(conn, items)
                _save_scan(conn, kind, scan)
                conn.commit()
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 保存清单失败: {e}")
                raise

    def save_pending_preserve(self, kind: str, items: List[Dict[str, Any]], scan: Optional[dict] = None):
        """保存清单；scan 为空时保留现有断点（与扫描结束保存语义一致）。"""
        if scan is None:
            _, scan = self.load_pending(kind)
        self.save_pending(kind, items, scan)

    def replace_artist(self, kind: str, uid: int, items: List[Dict[str, Any]],
                       scan: Optional[dict] = None):
        """只替换清单中某个画师的作品行（关注刷新断点续扫用）。

        相比 save_pending 的全量 DELETE + 重插，这里是增量事务，避免扫描很多
        画师时每次都重写整张 works 表。`scan` 为 None 时不改现有断点（由调用方在
        整段扫描结束时再写）。
        """
        conn = self.conn()
        with self._lock:
            try:
                conn.execute("BEGIN")
                conn.execute(
                    "DELETE FROM work_tags WHERE work_id IN"
                    " (SELECT id FROM works WHERE kind=? AND user_id=?)",
                    (kind, int(uid)),
                )
                conn.execute(
                    "DELETE FROM works WHERE kind=? AND user_id=?", (kind, int(uid))
                )
                for item in items:
                    _insert_work_row(conn, kind, item)
                _remember_authors(conn, items)
                _save_scan(conn, kind, scan)
                conn.commit()
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 增量保存画师 {uid} 清单失败: {e}")
                raise

    def begin_backfill(self, kind: str = "following") -> dict:
        """置位 kind 的 scan.backfill；已有回补进度时保留，不重置。"""
        conn = self.conn()
        with self._lock:
            try:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key=?", (f"scan_{kind}",)
                ).fetchone()
                try:
                    meta = json.loads(row[0]) if row and row[0] else {}
                except (TypeError, ValueError):
                    meta = {}
                if not isinstance(meta, dict):
                    meta = {}
                if not meta.get("backfill"):
                    meta["backfill"] = True
                    meta["complete"] = False
                    meta["done_uids"] = []
                conn.execute("BEGIN")
                _save_scan(conn, kind, meta)
                conn.commit()
                return meta
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 置位回补标记失败: {e}")
                raise

    def load_pending(self, kind: str) -> Tuple[List[Dict[str, Any]], Optional[dict]]:
        """读取清单，返回 (items, scan)。出错时为空清单。"""
        try:
            conn = self.conn()
            with self._lock:
                rows = conn.execute(
                    "SELECT id, type, title, page_count, create_date, user_id, user_name, urls, tags_json, done"
                    " FROM works WHERE kind=?",
                    (kind,),
                ).fetchall()
                tag_map: Dict[int, List[str]] = {}
                for wid, tname in conn.execute(
                    "SELECT wt.work_id, t.name"
                    " FROM work_tags wt"
                    " JOIN tags t ON t.id = wt.tag_id"
                    " JOIN works w ON w.id = wt.work_id AND w.kind = ?",
                    (kind,),
                ).fetchall():
                    tag_map.setdefault(wid, []).append(tname)
                items = [_work_to_item(r, tag_map.get(r[0], [])) for r in rows]
                scan = None
                row = conn.execute("SELECT value FROM meta WHERE key=?", (f"scan_{kind}",)).fetchone()
                if row:
                    try:
                        scan = json.loads(row[0])
                    except Exception:
                        scan = None
            return items, scan
        except Exception as e:
            log.error(f"[pixiv-sync] 读取 {kind} 清单失败: {e}")
            return [], None

    def counts(self, kind: str, done: Optional[int] = None) -> int:
        try:
            conn = self.conn()
            with self._lock:
                if done is None:
                    row = conn.execute("SELECT COUNT(*) FROM works WHERE kind=?", (kind,)).fetchone()
                else:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM works WHERE kind=? AND done=?", (kind, done)
                    ).fetchone()
            return int(row[0]) if row else 0
        except Exception:
            return 0

    def mark_done(self, kind: str, ids):
        """把清单中的作品标记为已下载（保留在清单，供统计）。"""
        conn = self.conn()
        with self._lock:
            try:
                conn.execute("BEGIN")
                for iid in ids:
                    conn.execute("UPDATE works SET done=1 WHERE id=? AND kind=?", (iid, kind))
                conn.commit()
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 更新清单 done 失败: {e}")

    def mark_done_ids(self, ids) -> int:
        """把清单中这些作品标记为已下载，返回更新的行数（不区分 kind）。

        本地导入（刷新记录 / 校验内容）拿到的是「本地有哪些作品」的集合，不知道每件
        作品当初进了哪个清单；而 `works.id` 是唯一主键，按 id 更新即可。分块是因为
        参数个数有上限，整库几万条记录不能塞进一条语句。
        """
        values = sorted({int(i) for i in ids})
        if not values:
            return 0
        conn = self.conn()
        updated = 0
        with self._lock:
            try:
                for start in range(0, len(values), 900):
                    chunk = values[start:start + 900]
                    placeholders = ",".join("?" * len(chunk))
                    cur = conn.execute(
                        f"UPDATE works SET done=1 WHERE done=0 AND id IN ({placeholders})",
                        tuple(chunk),
                    )
                    updated += cur.rowcount
                conn.commit()
                return updated
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 按已下载记录更新清单 done 失败: {e}")
                return 0

    def reset_done_ids(self, ids) -> int:
        """把指定作品在清单中的 done 标记重置为 0（用于「刷新记录/校验内容」）。

        返回实际修改的行数。只清理清单标记，不修改下载去重集合。
        """
        ids = {int(i) for i in ids}
        if not ids:
            return 0
        conn = self.conn()
        with self._lock:
            try:
                placeholders = ",".join("?" * len(ids))
                cur = conn.execute(
                    f"UPDATE works SET done=0 WHERE id IN ({placeholders})",
                    tuple(sorted(ids)),
                )
                conn.commit()
                return cur.rowcount
            except Exception as e:
                conn.rollback()
                log.error(f"[pixiv-sync] 重置清单 done 失败: {e}")
                return 0

    # ---------- 完整性（本地页数 vs 清单 page_count） ----------

    def work_page_counts(self) -> List[Tuple[int, str, int]]:
        """清单中所有作品的 (id, type, page_count)，供完整性校验用。"""
        try:
            conn = self.conn()
            with self._lock:
                rows = conn.execute("SELECT id, type, page_count FROM works").fetchall()
            return [(int(r[0]), r[1] or "", int(r[2] or 1)) for r in rows]
        except Exception as e:
            log.error(f"[pixiv-sync] 读取清单页数失败: {e}")
            return []

    def incomplete_ids(self, pages_by_id: Dict[int, Set[int]]) -> List[int]:
        """本地页数少于清单 page_count 的作品 id（清单没记录的作品不参与判断）。

        命中条件：清单里有该作品、本地至少有一个有效文件、本地页数不足。用于
        「校验内容」把半截下载移出去重集合重新入队，补齐缺的页。
        """
        out: List[int] = []
        for iid, wtype, page_count in self.work_page_counts():
            local = pages_by_id.get(iid)
            if not local:
                continue
            if len(local) < expected_pages(wtype, page_count):
                out.append(iid)
        return sorted(out)

    def importable_ids(self, pages_by_id: Dict[int, Set[int]]) -> Set[int]:
        """本地文件里可以并入去重集合的 id。

        清单已记录且本地页数不足的作品不并入 —— 否则半截下载会被重新认成
        「已下载」，缺的页再也补不回来（同步开始前的旧图导入与「刷新记录」共用本判据）。
        清单里没有的作品（取关、手动放入的旧图等）无从判断页数，照旧并入。
        页号集合为空的 id（本地一个有效文件都没有）同样不并入：把「什么都没下到」
        记成已下载，等价于把作品永久跳过。
        """
        local = {iid for iid, pages in pages_by_id.items() if pages}
        return local - set(self.incomplete_ids(pages_by_id))