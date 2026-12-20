'''
Copyright 2026 Flotiarenor

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.

通用 SQLite 缩略图缓存（媒体插件共享基建·数据面）。

从 image-viewer 的散文件缩略图实现泛化而来：任何「本地媒体 → 缩略图」的
插件（图片相册、视频封面抽帧、音频内嵌封面等）都可复用：

- 每个插件持有自己的 `ThumbCache` 实例，DB 文件放在各自数据根目录
  `.cache/thumbs.db`（数据跟数据走，换数据目录自动重建）；
- 键为相对路径，`source_mtime`（0.5s 容差）+ `source_size` 双条件失效校验，
  源文件替换后自动重生成；`generation` 列（默认 0）承接"解析来源或解码器切换"
  造成的封面字节变化，旧 generation 行自动失效并由重建覆盖（既有 DB 自动补列，
  缺列按 0 处理）；`render_version` 列记录默认生成器的渲染版本，升级后旧生成器
  产生的缩略图行自动失效重建，与调用方控制的 `generation` 相互独立；
- 单图按需生成（/thumbs 路由），批量并行生成（全量重建/同步任务）；
- `clear()` 先 `wal_checkpoint(TRUNCATE)` 再 `VACUUM`，并加进程级锁，
  避免与按需生成的连接交错导致收缩静默失败；
- 生成失败返回 None 且不写缓存（不缓存假缩略图）；默认生成器只在内核不可用 /
  unsupported_format / unknown_method 等允许的失败下回退 Pillow，too_large /
  parse_failed / internal / timeout 等不回退；Pillow 回退遵守与内核一致的文件大小、
  单边、像素与输出字节上限；回退原因与次数写入日志与 `fallback_stats()`；
- 实例登记在模块级弱引用表里，`cache_stats()` / `clear_all_caches()` 供壳回答
  "缩略图缓存占了多少、能不能一次清掉"（不需要插件配合，也不去猜插件的属性名）。

典型用法：
    cache = ThumbCache(root / '.cache' / 'thumbs.db', size=(300, 300))
    data, mime = cache.get('a/b.png', root / 'a/b.png')     # 按需生成
    cache.generate_bulk([('a/b.png', root/'a/b.png'), ...],  # 批量重建
                        progress_cb=..., stop_event=...)
    cache.delete('a/b.png')                                  # 文件删除/移动时
    cache.clear()                                            # 全量清空 + 收缩'''

import io
import logging
import os
import sqlite3
import threading
import time
import weakref
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

#: 默认生成器的渲染版本：默认缩略图的输出格式/尺寸/编码语义变化时递增。
#: 与调用方控制的 `generation`（解析来源或解码器切换）相互独立；旧行
#: （迁移前无此列，按 0 处理）不匹配当前版本时自动失效并重建。
THUMBNAIL_RENDER_VERSION = 1

#: Pillow 回退路径遵守与原生内核一致的资源上限（见 native/image/src/limits.rs
#: 与 native/core/src/limits.rs）；超限不生成缩略图，避免绕过内核的 too_large。
MAX_IMAGE_FILE_BYTES = 512 * 1024 * 1024
MAX_IMAGE_SIDE = 32_768
MAX_DECODE_PIXELS = 100_000_000
MAX_THUMBNAIL_BYTES = 8 * 1024 * 1024

#: 允许回退 Pillow 的内核错误码；内核不可用（status=unavailable）与 unsupported 状态
#: 总可回退。too_large / parse_failed / internal / timeout 等不回退，避免绕过上限或双倍耗时。
_FALLBACK_KERNEL_CODES = frozenset({
    'unsupported_format', 'unknown_method', 'decoder_unavailable', 'crashed',
})

DEFAULT_MIME_MAP = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.bmp': 'image/bmp',
    '.webp': 'image/webp',
}

# 保护「清空+收缩」段的进程级锁：VACUUM 需要独占数据库。
_CLEAR_LOCK = threading.Lock()

# 已创建的缓存实例登记表（弱引用：插件卸载后自动出表，不会把实例吊住）。
# 实例由各插件自己持有，而「一共占了多少、能不能一次清掉」是壳要回答的问题；
# 靠遍历插件实例猜属性名（`thumb_cache` / `_thumb_cache` 两种写法都在用）会在
# 插件改名后静默漏掉一个缓存，登记表把"谁在用这套缓存"变成一处事实。
_INSTANCES: "weakref.WeakSet[ThumbCache]" = weakref.WeakSet()
_INSTANCES_LOCK = threading.Lock()


class ThumbCache:
    """SQLite 缩略图缓存（WAL + mtime/size 失效校验 + 并行批量生成）。

    缩略图**生成**策略可扩展，三种方式任选：
    - 默认：原生内核 `image_thumbnail`（不可用或失败时回退 Pillow 图片缩放）；
    - 构造注入 `generator` 可调用对象（组合）：`generator(src_path) -> (bytes, mime) | None`，
      适合视频抽帧、音频内嵌封面等非图片源（media-player 等插件用）；
    - 子类覆写 `_generate()`（继承）：完全接管生成逻辑；
      覆写中调用 `super()._generate(src_path)` 可复用父类的「注入优先」逻辑。
    注意：generator 会被批量生成的线程池**并发调用**，需保证线程安全。
    """

    def __init__(self, db_path: Path, size: Tuple[int, int] = (300, 300),
                 mime_map: Optional[Dict[str, str]] = None,
                 workers: Optional[int] = None,
                 generator: Optional[Callable[[Path], Optional[Tuple[bytes, str]]]] = None,
                 generation: int = 0) -> None:
        self.db_path = Path(db_path)
        # 保持为具体的二元元组：tuple(size) 的静态类型是 tuple[int, ...]（变长），
        # 而 Pillow 的 thumbnail() 只接受二元组，显式解包能让类型与 IntEnum 都对上。
        self.size = (size[0], size[1])
        self.mime_map = dict(mime_map or DEFAULT_MIME_MAP)
        self.workers = workers or min(8, max(1, os.cpu_count() or 4))
        self._mtime_tolerance = 0.5
        # 封面结果世代：默认 0 保持既有调用者的行为；插件按解析/解码器切换递增。
        self.generation = int(generation)
        # 自定义生成器（可选）：优先于默认 Pillow 实现；子类也可直接覆写 _generate()
        self._generator = generator
        self._stats_lock = threading.Lock()
        self._fallback_stats: Dict[str, Any] = {
            'kernel_ok': 0,
            'kernel_failed': 0,
            'fallback_attempted': {},
            'fallback_succeeded': 0,
            'fallback_failed': {},
            'fallback_blocked': {},
        }
        with _INSTANCES_LOCK:
            _INSTANCES.add(self)

    # ===== 内部 =====

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS thumbs (
                path         TEXT PRIMARY KEY,
                source_mtime REAL NOT NULL DEFAULT 0,
                source_size  INTEGER NOT NULL DEFAULT 0,
                mime         TEXT NOT NULL DEFAULT 'image/jpeg',
                data         BLOB NOT NULL,
                created_at   REAL NOT NULL DEFAULT 0,
                generation   INTEGER NOT NULL DEFAULT 0,
                render_version INTEGER NOT NULL DEFAULT 0
            )
        ''')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(thumbs)').fetchall()}
        if 'generation' not in columns:
            # 既有 DB 补列：旧行按 0 处理，默认 generation=0 的调用者行为不变。
            try:
                conn.execute('ALTER TABLE thumbs ADD COLUMN generation INTEGER NOT NULL DEFAULT 0')
            except sqlite3.OperationalError:
                pass
        if 'render_version' not in columns:
            # 旧 DB 补列：旧行默认 render_version=0，低于当前渲染版本时自动失效重建。
            try:
                conn.execute(
                    'ALTER TABLE thumbs ADD COLUMN render_version INTEGER NOT NULL DEFAULT 0')
            except sqlite3.OperationalError:
                pass
        return conn

    # ===== 默认生成器的计数（回退原因与次数） =====

    def _record_stat(self, key: str, reason: Optional[str] = None) -> None:
        with self._stats_lock:
            if reason is None:
                self._fallback_stats[key] = int(self._fallback_stats.get(key, 0)) + 1
            else:
                bucket = self._fallback_stats[key]
                bucket[reason] = int(bucket.get(reason, 0)) + 1

    def fallback_stats(self) -> Dict[str, Any]:
        """默认生成器的内核成功/失败、回退尝试/成功/失败/被阻止的累计计数快照。"""
        with self._stats_lock:
            return {
                'kernel_ok': self._fallback_stats['kernel_ok'],
                'kernel_failed': self._fallback_stats['kernel_failed'],
                'fallback_attempted': dict(self._fallback_stats['fallback_attempted']),
                'fallback_succeeded': self._fallback_stats['fallback_succeeded'],
                'fallback_failed': dict(self._fallback_stats['fallback_failed']),
                'fallback_blocked': dict(self._fallback_stats['fallback_blocked']),
            }

    def _mime_for(self, rel_path: str) -> str:
        return self.mime_map.get(Path(rel_path).suffix.lower(), 'application/octet-stream')

    def _generate(self, src_path: Path) -> Optional[Tuple[bytes, str]]:
        """缩略图生成入口（扩展点）。

        优先级：构造注入的 generator > 子类覆写本方法 > 默认 Pillow 缩放。
        """
        if self._generator is not None:
            return self._generator(src_path)
        return self._default_generate(src_path)

    def _default_generate(self, src_path: Path) -> Optional[Tuple[bytes, str]]:
        """默认实现：优先走原生内核缩略图；仅对允许的内核失败回退 Pillow。

        回退原因与次数写入结构化日志和 `fallback_stats()`；too_large / parse_failed /
        internal / timeout 等不回退（返回 None，不写缓存），避免绕过资源上限或重复重活。
        """
        kernel_result, reason, fallback_allowed = self._kernel_thumbnail_attempt(src_path)
        if kernel_result is not None:
            self._record_stat('kernel_ok')
            return kernel_result
        self._record_stat('kernel_failed')
        reason = reason or 'unknown'
        if not fallback_allowed:
            self._record_stat('fallback_blocked', reason)
            log.warning('[thumb-cache] fallback event=blocked reason=%s', reason)
            return None
        self._record_stat('fallback_attempted', reason)
        log.info('[thumb-cache] fallback event=attempt reason=%s', reason)
        pillow_result, pillow_reason = self._pillow_generate_attempt(src_path)
        if pillow_result is not None:
            self._record_stat('fallback_succeeded')
            log.info('[thumb-cache] fallback event=success reason=%s', reason)
            return pillow_result
        pillow_reason = pillow_reason or 'unknown'
        self._record_stat('fallback_failed', pillow_reason)
        log.warning(
            '[thumb-cache] fallback event=failed reason=%s pillow_reason=%s',
            reason, pillow_reason,
        )
        return None

    def _kernel_thumbnail(self, src_path: Path) -> Optional[Tuple[bytes, str]]:
        """调用原生内核的 `image_thumbnail`；成功返回 (bytes, mime)，否则 None。"""
        result, _reason, _fallback_allowed = self._kernel_thumbnail_attempt(src_path)
        return result

    def _kernel_thumbnail_attempt(
        self, src_path: Path,
    ) -> Tuple[Optional[Tuple[bytes, str]], Optional[str], bool]:
        """返回 `(结果, 失败原因, 是否允许回退 Pillow)`；原因编码用于日志与计数。"""
        # Android 的进程内 Rust 库没有 sidecar。只要它已加载，就由它承担运行时
        # 算法，失败后也不回退 Pillow（APK 不安装 Pillow）。
        try:
            from shell.backend import image_native
            if image_native.available():
                try:
                    image = image_native.thumbnail(
                        src_path, self.size[0], self.size[1], 85,
                        max_decode_pixels=image_native.GALLERY_MAX_DECODE_PIXELS,
                    )
                    return (image.data, image.mime), None, False
                except image_native.NativeImageError as exc:
                    return None, f'{exc.status}:{exc.operation}', False
                except Exception as exc:
                    return None, f'inprocess_exception:{type(exc).__name__}', False
        except ImportError:
            pass
        try:
            from shell.backend.media_kernel import image_thumbnail
        except ImportError:
            return None, 'import_error', True
        try:
            outcome = image_thumbnail(
                src_path,
                quality=85,
                max_width=self.size[0],
                max_height=self.size[1],
            )
        except Exception as exc:
            return None, f'exception:{type(exc).__name__}', False
        status = getattr(outcome, 'status', None)
        error_code = getattr(outcome, 'error_code', None)
        if status == 'ok':
            value = getattr(outcome, 'value', None)
            if not isinstance(value, dict):
                return None, 'invalid_payload', False
            data = value.get('data')
            mime = value.get('mime')
            if not isinstance(data, bytes) or not isinstance(mime, str) or not mime:
                return None, 'invalid_payload', False
            return (data, mime), None, False
        if not isinstance(status, str) or not status:
            return None, 'invalid_outcome', False
        code = error_code if isinstance(error_code, str) and error_code else status
        if status == 'unavailable':
            return None, f'unavailable:{code}', True
        if status == 'unsupported':
            return None, f'unsupported:{code}', True
        if status == 'failed':
            reason = f'failed:{code}'
            return None, reason, code in _FALLBACK_KERNEL_CODES
        return None, f'{status}:{code}', False

    def _pillow_generate(self, src_path: Path) -> Optional[Tuple[bytes, str]]:
        """Pillow 缩放到 size；失败或超限返回 None（不复制原图当假缩略图）。"""
        result, _reason = self._pillow_generate_attempt(src_path)
        return result

    def _pillow_generate_attempt(
        self, src_path: Path,
    ) -> Tuple[Optional[Tuple[bytes, str]], Optional[str]]:
        """Pillow 回退实现：先按与内核对齐的资源上限检查，再缩放编码。"""
        try:
            from shell.backend import image_native
            if image_native.available():
                return None, 'native_image_required'
        except ImportError:
            pass
        try:
            from PIL import Image
        except ImportError:
            return None, 'pillow_import_error'
        try:
            st = Path(src_path).stat()
        except OSError as exc:
            return None, f'pillow_io:{type(exc).__name__}'
        if st.st_size > MAX_IMAGE_FILE_BYTES:
            return None, 'pillow_file_too_large'
        try:
            with Image.open(src_path) as img:
                width, height = img.size
                if width <= 0 or height <= 0:
                    return None, 'pillow_invalid_dimensions'
                if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
                    return None, 'pillow_side_too_large'
                if width * height > MAX_DECODE_PIXELS:
                    return None, 'pillow_pixels_too_large'
                img.thumbnail(self.size)
                fmt = (img.format or 'JPEG').upper()
                if fmt == 'JPG':
                    fmt = 'JPEG'
                if fmt not in ('JPEG', 'PNG', 'WEBP', 'GIF', 'BMP'):
                    fmt = 'JPEG'
                if fmt == 'JPEG' and img.mode in ('RGBA', 'LA', 'P'):
                    img = img.convert('RGB')
                out = io.BytesIO()
                if fmt == 'JPEG':
                    img.save(out, format='JPEG', quality=85, optimize=True)
                elif fmt == 'WEBP':
                    img.save(out, format='WEBP', quality=82, method=4)
                else:
                    img.save(out, format=fmt, optimize=True)
                data = out.getvalue()
                if len(data) > MAX_THUMBNAIL_BYTES:
                    return None, 'pillow_output_too_large'
                mime = self.mime_map.get('.' + fmt.lower(), 'image/jpeg')
                return (data, mime), None
        except Exception as exc:
            return None, f'pillow_error:{type(exc).__name__}'

    def _read_valid(self, conn: sqlite3.Connection, rel_path: str,
                    source_mtime: float, source_size: int) -> Optional[Tuple[bytes, str]]:
        try:
            row = conn.execute(
                'SELECT data, mime, source_mtime, source_size, generation, render_version '
                'FROM thumbs WHERE path = ?',
                (rel_path,),
            ).fetchone()
        except sqlite3.OperationalError:
            # 缺 generation / render_version 列的旧库（补列失败或只读打开）：旧行不可信。
            return None
        if row and abs(float(row[2]) - float(source_mtime)) < self._mtime_tolerance \
                and int(row[3]) == int(source_size) \
                and int(row[4]) == self.generation \
                and int(row[5]) == THUMBNAIL_RENDER_VERSION:
            return row[0], row[1]
        return None

    def _write(self, conn: sqlite3.Connection, rel_path: str,
               data: bytes, mime: str, source_mtime: float, source_size: int) -> None:
        conn.execute(
            'INSERT OR REPLACE INTO thumbs(path, source_mtime, source_size, mime, data, '
            'created_at, generation, render_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (rel_path, source_mtime, source_size, mime, data, time.time(), self.generation,
             THUMBNAIL_RENDER_VERSION),
        )

    # ===== 单图：按需生成（/thumbs 路由用） =====

    def get(self, rel_path: str, src_path: Path) -> Optional[Tuple[bytes, str]]:
        """从缓存读取有效缩略图；未命中时生成并写回。返回 (data, mime) 或 None。"""
        try:
            st = Path(src_path).stat()
        except OSError:
            return None
        try:
            conn = self._connect()
            try:
                cached = self._read_valid(conn, rel_path, st.st_mtime, st.st_size)
                if cached:
                    return cached
                generated = self._generate(Path(src_path))
                if generated is None:
                    return None
                data, mime = generated
                self._write(conn, rel_path, data, mime, st.st_mtime, st.st_size)
                conn.commit()
                return data, mime
            finally:
                conn.close()
        except Exception:
            return None

    def put(self, rel_path: str, data: bytes, mime: str, src_path: Path) -> bool:
        """外部回写的缩略图直接入库（不经过生成器）。

        供前端 canvas 抽帧等场景使用：源文件 mtime/size 一并记录，
        后续 get() 的失效校验语义保持一致（源文件替换后条目自动失效）。
        """
        try:
            st = Path(src_path).stat()
        except OSError:
            return False
        try:
            conn = self._connect()
            try:
                self._write(conn, rel_path, data, mime, st.st_mtime, st.st_size)
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception:
            return False

    def has(self, rel_path: str, src_path: Path) -> bool:
        """缓存中是否存在对应当前源文件的有效条目（只读检查，不生成）。

        供前端「按浏览位置预取封面」等场景批量判断缺失项。
        """
        try:
            st = Path(src_path).stat()
        except OSError:
            return False
        try:
            conn = self._connect()
            try:
                return self._read_valid(conn, rel_path, st.st_mtime, st.st_size) is not None
            finally:
                conn.close()
        except Exception:
            return False

    def has_many(self, items: List[Tuple[str, Path]]) -> List[str]:
        """批量判断哪些条目缺少有效缓存（单连接查询）。

        items: [(rel_path, src_path), ...]；返回缺失的 rel_path 列表。
        语义与 has() 一致：源文件 stat 失败同样视为缺失。供预取封面等
        场景批量判定，避免 N 次建连（每次建连含建表/PRAGMA 开销）。
        """
        if not items:
            return []
        try:
            missing = []
            checked = []
            for rel, src in items:
                try:
                    st = Path(src).stat()
                except OSError:
                    missing.append(rel)
                    continue
                checked.append((rel, st.st_mtime, st.st_size))
            if checked:
                conn = self._connect()
                try:
                    for rel, mtime, size in checked:
                        if self._read_valid(conn, rel, mtime, size) is None:
                            missing.append(rel)
                finally:
                    conn.close()
            return missing
        except Exception:
            return [rel for rel, _ in items]

    def prune(self, existing_keys: set) -> int:
        """删除不在 existing_keys 中的缓存条目（源文件已删除/移动的孤儿）。

        供深度扫描等「索引完整」时机调用，防止 DB 无限膨胀。
        返回删除条数。
        """
        try:
            conn = self._connect()
            try:
                cur = conn.execute('SELECT path FROM thumbs')
                keys = [row[0] for row in cur.fetchall()]
                stale = [k for k in keys if k not in existing_keys]
                for k in stale:
                    conn.execute('DELETE FROM thumbs WHERE path = ?', (k,))
                conn.commit()
                return len(stale)
            finally:
                conn.close()
        except Exception:
            return 0

    # ===== 批量：并行生成（全量重建 / 同步任务用） =====

    def generate_bulk(self, items: List[Tuple[str, Path]],
                      progress_cb: Optional[Callable] = None,
                      stop_event: Optional[threading.Event] = None) -> Dict[str, Any]:
        """批量生成缩略图到 SQLite。

        items: [(rel_path, src_path), ...]；多线程生成（默认按 CPU 核数），
        主线程单连接写入；progress_cb(processed, total, current, errors)。
        返回 {'processed': n, 'total': n, 'errors': [...]}。
        """
        items = list(items)
        total = len(items)
        processed = 0
        errors: List[str] = []
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()

        def commit_progress(rel):
            nonlocal processed
            if processed % 50 == 0:
                conn.commit()
            if progress_cb:
                progress_cb(processed, total, rel, errors)

        try:
            # 预检：跳过已有有效缩略图
            pending = []
            for rel, src in items:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    st = Path(src).stat()
                except OSError:
                    errors.append(rel)
                    processed += 1
                    commit_progress(rel)
                    continue
                row = self._read_valid(conn, rel, st.st_mtime, st.st_size)
                if row:
                    processed += 1
                    commit_progress(rel)
                    continue
                pending.append((rel, str(src), st.st_mtime, st.st_size))

            # 并行生成（worker 只做 Pillow 解码，无 DB 访问）
            executor = ThreadPoolExecutor(max_workers=self.workers)
            futures: Dict[Any, Tuple[str, float, int]] = {}
            pending_iter = iter(pending)

            def submit_next():
                try:
                    rel, src_str, mtime, size = next(pending_iter)
                except StopIteration:
                    return None
                fut = executor.submit(self._generate_one, src_str)
                futures[fut] = (rel, mtime, size)
                return fut

            try:
                for _ in range(min(self.workers * 2, len(pending))):
                    if submit_next() is None:
                        break

                while futures:
                    if stop_event is not None and stop_event.is_set():
                        for fut in list(futures):
                            fut.cancel()
                        break
                    done, _ = wait(list(futures), timeout=0.2, return_when=FIRST_COMPLETED)
                    if not done:
                        continue
                    for fut in done:
                        rel, mtime, size = futures.pop(fut)
                        if fut.cancelled():
                            # 取消请求期间被撤下的任务不算错误，也不写进度：
                            # 当成错误会让调用方在 cancelled 结果里看到一批虚假 errors。
                            continue
                        try:
                            result = fut.result()
                        except Exception as e:
                            errors.append(f'{rel}: {e}')
                            processed += 1
                            commit_progress(rel)
                            submit_next()
                            continue
                        if result is None:
                            errors.append(rel)
                        else:
                            data, mime = result
                            self._write(conn, rel, data, mime, mtime, size)
                        processed += 1
                        commit_progress(rel)
                        submit_next()
            finally:
                # 必须 wait=True：cancel_futures 只能取消"还没开始"的任务，
                # 已在解码的会在池线程里继续跑。历史写法 shutdown(wait=False) 会让
                # 本函数在网络连接关闭后立刻返回，而池线程仍在解码——既拖住进程退出，
                # 也与紧随其后的 clear()（wal_checkpoint + VACUUM）抢同一份 DB。
                executor.shutdown(wait=True, cancel_futures=True)

            conn.commit()
        finally:
            conn.close()
        return {'processed': processed, 'total': total, 'errors': errors}

    def _generate_one(self, src_str: str):
        """供线程池调用的模块内 worker：返回 (data, mime) 或 None。"""
        return self._generate(Path(src_str))

    # ===== 维护 =====

    def delete(self, rel_path: str) -> None:
        """删除某条缓存（源文件删除/移动/重新生成时调用）。"""
        try:
            conn = self._connect()
            try:
                conn.execute('DELETE FROM thumbs WHERE path = ?', (rel_path,))
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass

    def clear(self) -> None:
        """清空全部缓存并收缩 DB 文件（先 checkpoint 合并 WAL 再 VACUUM）。"""
        try:
            conn = self._connect()
            try:
                with _CLEAR_LOCK:
                    conn.execute('DELETE FROM thumbs')
                    conn.commit()
                    try:
                        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                    except Exception:
                        pass
                    conn.execute('VACUUM')
            finally:
                conn.close()
        except Exception:
            pass

    def stats(self) -> Dict[str, int]:
        """该缓存的条目数与磁盘占用（DB + WAL/SHM）。

        DB 文件还不存在时直接返回 0：不调 `_connect()`，否则"看一眼占用"就会
        给每个插件凭空建出一个空数据库。文件损坏 / 表缺失时占用照报，条目数记 0。
        """
        if not self.db_path.exists():
            return {'count': 0, 'bytes': 0}
        count = 0
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=15)
            try:
                row = conn.execute('SELECT COUNT(*) FROM thumbs').fetchone()
                count = int(row[0]) if row else 0
            finally:
                conn.close()
        except Exception:
            count = 0
        return {'count': count, 'bytes': self._disk_bytes()}

    def _disk_bytes(self) -> int:
        """DB 及其 WAL / SHM 副文件的实际占用（缺失的按 0 计）。"""
        total = 0
        for suffix in ('', '-wal', '-shm'):
            try:
                total += self.db_path.with_name(self.db_path.name + suffix).stat().st_size
            except OSError:
                pass
        return total

    def close(self) -> None:
        """无长连接（每次操作短连接），保留接口便于对称管理。"""


# ===== 进程级维护入口（集中设置页的「数据与缓存」段用） =====

def all_caches() -> List["ThumbCache"]:
    """当前进程内所有缩略图缓存实例的快照（先取快照再遍历，避免迭代中改动）。"""
    with _INSTANCES_LOCK:
        return list(_INSTANCES)


def cache_stats() -> List[Dict[str, Any]]:
    """全部缓存的占用快照：[{path, count, bytes}, ...]，按路径排序保证显示稳定。"""
    items = [{'path': str(cache.db_path), **cache.stats()} for cache in all_caches()]
    return sorted(items, key=lambda item: item['path'])


def clear_all_caches() -> Dict[str, int]:
    """清空所有缓存，返回 {caches: 实例数, freed_bytes: 释放字节数}。

    逐个调用实例自己的 `clear()`（而不是删文件）：SQLite 句柄由实例管理，
    外部直接删一个还开着的 DB 在 Windows 上会失败，而且 WAL 会留下孤儿文件。
    """
    caches = all_caches()
    before = sum(cache.stats()['bytes'] for cache in caches)
    for cache in caches:
        cache.clear()
    after = sum(cache.stats()['bytes'] for cache in caches)
    return {'caches': len(caches), 'freed_bytes': max(0, before - after)}
