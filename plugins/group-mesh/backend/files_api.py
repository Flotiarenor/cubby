"""按空间隔离的文件共享、远端浏览、256 KiB 二进制传输、物化与镜像 API 组件。"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from shell.groupmesh.coordinator import MeshCoordinator


class FilesApi:
    """暴露全套必传 `space_id` 的文件共享接口，并接入壳统一刷新基建。"""

    def __init__(
        self,
        coord: MeshCoordinator,
        rules: Any,
        engine_getter: Callable[[], Any],
    ) -> None:
        self._coord = coord
        self._rules = rules
        self._engine = engine_getter

    def add_share(
        self,
        opts: Any = None,
        space_id: str = '',
        share_id: str = '',
        path: str = '',
        read: str = 'group',
        write: str = 'owner',
        max_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.files.add_share(
                self._rules.require_space_id(o, space_id),
                share_id=str(o.get('share_id') if 'share_id' in o else share_id),
                path=str(o.get('path') if 'path' in o else path),
                read=str(o.get('read') if 'read' in o else read),
                write=str(o.get('write') if 'write' in o else write),
                max_bytes=o.get('max_bytes') if 'max_bytes' in o else max_bytes,
            )
        )

    def remove_share(
        self,
        opts: Any = None,
        space_id: str = '',
        share_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.files.remove_share(
                self._rules.require_space_id(o, space_id),
                str(o.get('share_id') if 'share_id' in o else share_id),
            )
        )

    def refresh_share_roots(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)

        def _act() -> Dict[str, Any]:
            sid = self._rules.require_space_id(o, space_id)
            eng = self._engine()
            action = None
            if eng is not None:
                rep = eng.sync('', force=True)
                action = rep.get('action')
            roots = self._coord.files.list_local_shares(sid, scan_usage=True)
            return {
                'success': True,
                'space_id': sid,
                'roots': roots,
                'scanned_at': int(time.time()),
                'action': action,
            }

        return self._rules.run(_act)

    def list_peers(
        self,
        opts: Any = None,
        space_id: str = '',
        refresh: bool = True,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        ref = bool(o.get('refresh')) if 'refresh' in o else bool(refresh)
        return self._rules.run(
            lambda: self._coord.files.list_peers(
                self._rules.require_space_id(o, space_id),
                refresh=ref,
            )
        )

    def list_remote(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
        path: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dref = str(o.get('device_id') or o.get('device_key') or device_id or '')
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        rel = str(o.get('path') if 'path' in o else path)
        return self._rules.run(
            lambda: self._coord.files.list_remote(
                self._rules.require_space_id(o, space_id),
                device_ref=dref,
                share_id=sh,
                path=rel,
            )
        )

    def download_remote(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
        path: str = '',
        overwrite: bool = True,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dref = str(o.get('device_id') or o.get('device_key') or device_id or '')
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        rel = str(o.get('path') or o.get('remote_path') or path or '')
        ow = bool(o.get('overwrite')) if 'overwrite' in o else bool(overwrite)
        return self._rules.run(
            lambda: self._coord.files.download_remote(
                self._rules.require_space_id(o, space_id),
                device_ref=dref,
                share_id=sh,
                remote_path=rel,
                overwrite=ow,
            )
        )

    def upload_remote(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
        local_path: str = '',
        remote_path: str = '',
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dref = str(o.get('device_id') or o.get('device_key') or device_id or '')
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        lpath = str(o.get('local_path') if 'local_path' in o else local_path)
        rpath = str(o.get('remote_path') if 'remote_path' in o else remote_path)
        ow = bool(o.get('overwrite')) if 'overwrite' in o else bool(overwrite)
        return self._rules.run(
            lambda: self._coord.files.upload_remote(
                self._rules.require_space_id(o, space_id),
                device_ref=dref,
                share_id=sh,
                local_path=lpath,
                remote_path=rpath,
                overwrite=ow,
            )
        )

    def upload_status(
        self,
        opts: Any = None,
        space_id: str = '',
        task_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        tid = str(o.get('task_id') if 'task_id' in o else task_id)
        return self._rules.run(
            lambda: self._coord.files.upload_status(
                self._rules.require_space_id(o, space_id),
                task_id=tid,
            )
        )

    def cancel_upload(
        self,
        opts: Any = None,
        space_id: str = '',
        task_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        tid = str(o.get('task_id') if 'task_id' in o else task_id)
        return self._rules.run(
            lambda: self._coord.files.cancel_upload(
                self._rules.require_space_id(o, space_id),
                task_id=tid,
            )
        )

    def materialize_remote(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
        path: str = '',
        max_depth: int = 16,
        max_entries: int = 5000,
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dref = str(o.get('device_id') or o.get('device_key') or device_id or '')
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        rel = str(o.get('path') if 'path' in o else path)
        mdepth = int(o.get('max_depth') if 'max_depth' in o else max_depth)
        ment = int(o.get('max_entries') if 'max_entries' in o else max_entries)
        return self._rules.run(
            lambda: self._coord.files.materialize_remote(
                self._rules.require_space_id(o, space_id),
                device_ref=dref,
                share_id=sh,
                path=rel,
                max_depth=mdepth,
                max_entries=ment,
            )
        )

    def mirror_share(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
        destination: str = '',
        max_entries: int = 5000,
        path: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        dref = str(o.get('device_id') or o.get('device_key') or device_id or '')
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        dest = str(o.get('destination') if 'destination' in o else destination)
        rel = str(o.get('path') if 'path' in o else path)
        ment = int(o.get('max_entries') if 'max_entries' in o else max_entries)
        return self._rules.run(
            lambda: self._coord.files.mirror_share(
                self._rules.require_space_id(o, space_id),
                device_ref=dref,
                share_id=sh,
                destination=dest,
                max_entries=ment,
                path=rel,
            )
        )

    def remote_cache(self, opts: Any = None, space_id: str = '') -> Dict[str, Any]:
        o = self._rules.opts(opts)
        return self._rules.run(
            lambda: self._coord.files.remote_cache(self._rules.require_space_id(o, space_id))
        )

    def clear_remote_cache(
        self,
        opts: Any = None,
        space_id: str = '',
        device_id: str = '',
        share_id: str = '',
    ) -> Dict[str, Any]:
        o = self._rules.opts(opts)
        did = str(o.get('device_id') if 'device_id' in o else device_id)
        sh = str(o.get('share_id') if 'share_id' in o else share_id)
        return self._rules.run(
            lambda: self._coord.files.clear_remote_cache(
                self._rules.require_space_id(o, space_id),
                device_id=did,
                share_id=sh,
            )
        )

    def freshness_spec(self) -> Dict[str, Any]:
        return {
            'roots': self._coord.files.all_local_share_paths,
            'track_entries': False,
            'include': (),
            'derive': lambda *_a, **_k: None,
            'prune': lambda *_a, **_k: 0,
            'on_dirs_changed': lambda *_a, **_k: self._coord.notifier.bump(),
            'on_verified': lambda *_a, **_k: 0,
            'on_pass_end': lambda *_a, **_k: None,
            'rebuild': lambda *_a, **_k: 0,
            'content_version': 2,
        }
