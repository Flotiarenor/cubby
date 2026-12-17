# -*- coding: utf-8 -*-
"""Pixiv 关注清单一次性回补脚本（pixiv-sync 伴侣工具，独立命令行程序）

用途：旧版关注增量按「整页已入库即停」会漏掉老画师的新作；新版增量只在「整页已
入库且回到完整同步下界」时停，但逐画师尾巴仍遇到已知作品就停，所以历史漏项不会
被自动补回。本工具把 works.db 里 `meta.scan_following` 的 `backfill` 标记置真；
下一次「同步关注作品」（或「只更新名单」）会对所有关注画师做一次全量翻底，结果
按合并路径并入现有清单（保留已有行的 done 与来源状态），全部完成后插件自动清除
标记并写下新的完整同步下界。

为什么只置标记、不在工具里直接拉清单：拉取要走 Pixiv 接口与认证，还需要限速与
续跑；这些只在应用进程里成立，工具只负责改库标记并给出操作步骤。

运行方式：
  1. 停掉正在跑的同步任务（建议先备份 `<下载根>/.cache/pixiv-sync/`）；
  2. 运行本工具并按提示确认（只读一次确认；非交互运行必须显式给 `--yes`）；
  3. 打开应用，点「同步关注作品」（只看清单不下载时可用「只更新名单」）；
  4. 每轮最多重扫 `max_artists` 位画师，关注较多时重复点几次，标记在全部完成后
     自动清除（工具可重复运行，已在回补时不会重置进度）。

参数：
  --root <相册根目录>   指定下载根目录（含 pixiv/ 与 .cache/pixiv-sync/）
  --yes                 跳过确认，直接置位
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from cli_support import is_tty, resolve_root

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

CACHE_SUBDIR = Path(".cache") / "pixiv-sync"


def load_scan_meta(db_path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """读取 `meta.scan_following`；返回 (meta, 错误文案)。没有任何断点时返回 ({}, None)。"""
    if not db_path.exists():
        return None, f"未找到清单库: {db_path}（先在应用里同步过一次让库建起来）"
    try:
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key='scan_following'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        if "no such table" in str(e).lower():
            return {}, None
        return None, f"读取 works.db 失败: {e}"
    if not row or row[0] is None:
        return {}, None
    try:
        data = json.loads(row[0])
    except (TypeError, ValueError):
        return None, "meta.scan_following 不是合法 JSON，未做修改"
    if not isinstance(data, dict):
        return None, "meta.scan_following 不是 JSON 对象，未做修改"
    return data, None


def mark_backfill(db_path: Path, meta: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """把 backfill 置真并写回；已置真时保留回补进度（可重复运行）。"""
    updated = dict(meta)
    if not updated.get("backfill"):
        # 新一轮回补：清掉上一轮的画师进度，保留 synced_at（未完成时下界不往前跳）。
        updated["backfill"] = True
        updated["complete"] = False
        updated["done_uids"] = []
    try:
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("scan_following", json.dumps(updated, ensure_ascii=False)),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return None, f"写入 works.db 失败: {e}"
    return updated, None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pixiv 关注清单一次性回补：置位 works.db 的 backfill 标记",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
        "  交互:        python pixiv_backfill_following.py\n"
        "  指定根目录:  python pixiv_backfill_following.py --root D:\\data\n"
        "  非交互:      python pixiv_backfill_following.py --root D:\\data --yes\n",
    )
    parser.add_argument("--root", help="下载根目录（含 pixiv/ 与 .cache/pixiv-sync/）")
    parser.add_argument("--yes", action="store_true", help="跳过确认，直接置位")
    args = parser.parse_args(argv)

    print("=" * 60)
    print("Pixiv 关注清单回补工具（只改断点标记，不拉取、不动图片）")
    print("=" * 60)

    root = resolve_root(args.root)
    db_path = root / CACHE_SUBDIR / "works.db"
    print(f"清单库: {db_path}")

    meta, error = load_scan_meta(db_path)
    if error:
        print(f"! {error}")
        return 1
    current = meta or {}
    done_count = len(current.get("done_uids") or []) if isinstance(
        current.get("done_uids"), list) else 0
    print(
        "当前 scan_following: complete=%s / done_uids=%d 位 / synced_at=%s / backfill=%s"
        % (
            bool(current.get("complete")),
            done_count,
            "有" if isinstance(current.get("synced_at"), (int, float)) else "无",
            bool(current.get("backfill")),
        )
    )
    if current.get("backfill"):
        print("已有待回补标记；重复运行不会重置已完成画师的进度。")
    else:
        print("未置位：将置 backfill 标记并清零进度（complete=False、done_uids=[]）。")
    print("操作步骤:")
    print("  1. 先备份 <下载根>/.cache/pixiv-sync/，并停掉正在跑的同步任务。")
    print("  2. 重新打开应用，点「同步关注作品」（只看清单可用「只更新名单」）。")
    print("  3. 每轮最多重扫 max_artists 位画师；关注较多时重复点几次，全部完成后")
    print("     标记自动清除。回补只补清单并保留已有行，不删除本地文件。")

    if not args.yes:
        if not is_tty():
            print("非交互运行且未给 --yes，未做任何修改。")
            return 1
        try:
            ans = input("确认置位关注清单回补标记？[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans not in ("y", "yes"):
            print("已取消，未做任何修改。")
            return 1

    updated, error = mark_backfill(db_path, current)
    if error or updated is None:
        print(f"! {error or '写入失败'}")
        return 1
    print()
    print("已置位 backfill 标记。下一步: 打开应用并触发一次「同步关注作品」或「只更新名单」。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
