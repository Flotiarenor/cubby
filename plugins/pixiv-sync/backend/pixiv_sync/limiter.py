"""全局请求速率控制与限流异常，以及任务级 API 请求计数。"""

import logging
import random
import threading
import time

log = logging.getLogger(__name__)


class RateLimitError(Exception):
    """Pixiv 限流（HTTP 429）：任务应立即停止，等待冷却后重试。"""


class RequestBudgetExceeded(Exception):
    """本轮全量扫描的 API 请求预算已用完，调用方按截断处理。"""


class RequestBudget:
    """一轮全量扫描共享的 API 请求预算（线程安全、精确不超发）。"""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._used = 0
        self._lock = threading.Lock()

    def consume(self) -> bool:
        with self._lock:
            if self._used >= self._limit:
                return False
            self._used += 1
            return True

    @property
    def used(self) -> int:
        with self._lock:
            return self._used


class RateLimiter:
    """全局请求速率控制（令牌桶），避免触发 pixiv app-api 的 429 限流。

    rate 为每秒请求数（可配置）；间隔带随机抖动（-20% ~ +40%），
    避免固定节律、更接近自然请求模式。
    """

    def __init__(self, rate: float = 3.0):
        self._lock = threading.Lock()
        self._last = 0.0
        self._rate = max(0.5, min(10.0, rate))
        self._calls = 0

    def set_rate(self, rate: float):
        with self._lock:
            self._rate = max(0.5, min(10.0, float(rate)))

    def wait(self, stop_event=None):
        """按全局速率排队；传入 stop_event 时等待可被取消立刻打断。"""
        with self._lock:
            self._calls += 1
            now = time.time()
            base = 1.0 / self._rate
            interval = base * (1 + random.uniform(-0.2, 0.4))
            # 先预约下一个可用时隙，再在锁外 sleep；这样 set_rate() 不会被
            # 正在 sleep 的请求阻塞，多个调用方也不会同时拿到同一个时隙。
            self._last = max(self._last, now) + interval
            wait = max(0.0, self._last - interval - now)
        if wait:
            if stop_event is not None:
                stop_event.wait(wait)
            else:
                time.sleep(wait)

    @property
    def calls(self) -> int:
        """经过限速器的 API 请求总数（单调递增，跨任务累计）。"""
        with self._lock:
            return self._calls


class RequestMetrics:
    """记录一段同步任务内经过限速器的 API 请求数，并写回任务字段与日志。"""

    def __init__(self, limiter: RateLimiter) -> None:
        self._limiter = limiter
        self._start = limiter.calls

    def apply(self, task: dict) -> int:
        used = self._limiter.calls - self._start
        task["api_requests"] = used
        if task.get("error"):
            log.warning("[pixiv-sync] 本次任务 API 请求 %d 次后失败: %s",
                        used, task.get("error"))
        elif used:
            log.info("[pixiv-sync] 本次任务 API 请求 %d 次", used)
        return used
