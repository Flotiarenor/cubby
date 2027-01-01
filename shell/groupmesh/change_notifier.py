"""Instance-scoped monotonic revision long-poll notifier (`wait_changed`)."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, Optional

from .agent_bridge import MeshError

MAX_WAITERS = 64
MAX_WAIT_TIMEOUT_SECONDS = 20.0


class ChangeNotifier:
    """Monotonic revision counter with bounded concurrent long-poll waiters."""

    def __init__(self, max_waiters: int = MAX_WAITERS) -> None:
        self._cond = threading.Condition()
        self._epoch = uuid.uuid4().hex[:16]
        self._revision = 1
        self._waiters = 0
        self._max_waiters = max_waiters
        self._closed = False

    @property
    def epoch(self) -> str:
        return self._epoch

    @property
    def revision(self) -> int:
        with self._cond:
            return self._revision

    def bump(self) -> int:
        """Increment monotonic revision and wake all active `wait_changed` callers."""
        with self._cond:
            self._revision += 1
            rev = self._revision
            self._cond.notify_all()
            return rev

    def close(self) -> None:
        """Mark notifier closed and wake all pending waiters cleanly."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def wait_changed(
        self,
        since_revision: Optional[int] = None,
        epoch: Optional[str] = None,
        timeout_s: float = 15.0,
    ) -> Dict[str, Any]:
        clamped_timeout = min(max(0.0, float(timeout_s)), MAX_WAIT_TIMEOUT_SECONDS)
        with self._cond:
            if self._closed:
                return {
                    'success': True,
                    'changed': False,
                    'revision': self._revision,
                    'epoch': self._epoch,
                    'closed': True,
                }
            if epoch is not None and epoch != self._epoch:
                return {
                    'success': True,
                    'changed': True,
                    'revision': self._revision,
                    'epoch': self._epoch,
                }
            if since_revision is None or since_revision != self._revision:
                return {
                    'success': True,
                    'changed': True,
                    'revision': self._revision,
                    'epoch': self._epoch,
                }
            if clamped_timeout <= 0.0:
                return {
                    'success': True,
                    'changed': False,
                    'revision': self._revision,
                    'epoch': self._epoch,
                }
            if self._waiters >= self._max_waiters:
                raise MeshError(
                    'too_many_waiters',
                    f'超过最大并发长轮询上限 ({self._max_waiters})',
                )
            self._waiters += 1
            deadline = time.monotonic() + clamped_timeout
            try:
                while not self._closed and self._revision == since_revision:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        break
                    self._cond.wait(remaining)
                if self._closed:
                    return {
                        'success': True,
                        'changed': self._revision != since_revision,
                        'revision': self._revision,
                        'epoch': self._epoch,
                        'closed': True,
                    }
                return {
                    'success': True,
                    'changed': self._revision != since_revision,
                    'revision': self._revision,
                    'epoch': self._epoch,
                }
            finally:
                self._waiters -= 1
