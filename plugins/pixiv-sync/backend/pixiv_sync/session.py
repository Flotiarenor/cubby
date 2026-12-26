"""Pixiv 客户端、认证与全局限速。

状态自持：客户端缓存、令牌轮换回写、限速器与 429 冷却截止时间都在这里。
`refresh_token` 由 Pixiv 在认证时轮换，回写设置是账号级副作用，因此持久化端口的
调用点也收在本组件内，而不是散在任务线程里。

任务级客户端：取消后允许立刻开始下一个任务，旧的收尾线程仍在跑，因此每个任务用
`task_scope()` 拿自己的 `PixivClient`（各自持有取消令牌），共享缓存只留给没有任务
上下文的调用方（OAuth 向导、设置切换、旧用例注入）。并发任务的认证在 `_auth_lock`
内串行，令牌轮换不会互相覆盖。
"""

import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, Optional

from pixiv_mini import PixivClient, PixivError

from shell.backend.ports import SettingsPort

from .limiter import RateLimiter

log = logging.getLogger(__name__)


class PixivSession:
    def __init__(self, settings: SettingsPort,
                 persist_setting: Callable[[str, Any], bool]) -> None:
        # 回写设置不用 ports.PersistPort：它的 save_settings 形参名与
        # PluginBase 的实现不一致，结构化协议在这里不成立（类型检查会拒绝）；
        # 本组件只需要"写单个键"这一件事，窄成可调用对象更准确。
        self._settings = settings
        self._persist_setting = persist_setting
        try:
            initial_rate = float(self._settings.setting("rate_limit", 3))
        except (TypeError, ValueError):
            initial_rate = 3.0
        self.limiter = RateLimiter(rate=initial_rate)
        self._client: Optional[PixivClient] = None
        self._injected = False
        self._rate_limited_until: Optional[float] = None
        self._task_client: ContextVar[Optional[PixivClient]] = ContextVar(
            "pixiv_sync_task_client", default=None
        )
        self._auth_lock = threading.Lock()

    # ---------- 客户端 ----------

    @property
    def cached_client(self) -> Optional[PixivClient]:
        return self._client

    @cached_client.setter
    def cached_client(self, value: Optional[PixivClient]) -> None:
        self._client = value
        # 外部注入的客户端（旧装配与用例）优先复用，任务作用域不再另建。
        self._injected = value is not None

    def reset_client(self) -> None:
        """丢弃缓存的共享客户端（代理或凭据变了，下一次调用重新创建）。"""
        self._client = None
        self._injected = False

    def _build_client(self) -> PixivClient:
        kwargs: Dict[str, Any] = {"timeout": 30}
        proxy = (self._settings.setting("proxy") or "").strip()
        if proxy:
            if "://" not in proxy:
                proxy = f"http://{proxy}"  # 允许只填 127.0.0.1:7890
            kwargs["proxies"] = {"https": proxy, "http": proxy}
        return PixivClient(**kwargs)

    def new_client(self) -> PixivClient:
        """为一次任务创建独立客户端；外部注入的客户端直接复用。"""
        if self._client is not None and self._injected:
            return self._client
        return self._build_client()

    def client(self) -> PixivClient:
        """当前任务上下文的客户端；没有任务上下文时返回共享缓存。"""
        active = self._task_client.get()
        if active is not None:
            return active
        if self._client is None:
            self._client = self._build_client()
        return self._client

    @contextmanager
    def task_scope(self) -> Iterator[PixivClient]:
        """为本任务提供独立客户端；嵌套调用复用同一实例。"""
        current = self._task_client.get()
        if current is not None:
            yield current
            return
        client = self.new_client()
        token = self._task_client.set(client)
        try:
            yield client
        finally:
            self._task_client.reset(token)

    # ---------- 认证 ----------

    def authenticate(self) -> None:
        """用 refresh_token 换 access_token，并回写 Pixiv 可能轮换的 refresh_token。

        轮换后的 token 写不进设置时只记 warning（本会话的 client 仍带着新 token 可用，
        重启后需要重新授权）：认证本身的失败仍以抛 `PixivError` 表达，`None` 返回值
        语义不变。并发任务的认证在锁内串行，令牌按最新设置轮换。
        """
        with self._auth_lock:
            token = (self._settings.setting("refresh_token") or "").strip()
            if not token:
                raise PixivError("未配置 refresh_token，请先在设置中填写")
            client = self.client()
            client.auth(refresh_token=token)
            rotated = client.refresh_token
            if rotated and rotated != token:
                if not self._persist_setting("refresh_token", rotated):
                    # 轮换后的 token 没落盘：本会话的 client 已经带着新 token，还能继续用，
                    # 设置文件里仍是旧值（下次启动拿它去认证，多半已被 Pixiv 判无效）。
                    # 不能打"已回写"——否则"为什么过一段时间就要重新授权"在日志里查不到。
                    log.warning("[pixiv-sync] refresh_token 已轮换但未能保存："
                                "本会话仍可用，重启后需要重新授权")
                    return
                log.info("[pixiv-sync] refresh_token 已轮换，自动回写设置")

    # ---------- 限速 ----------

    def note_rate_limited(self, cooldown: float = 600.0) -> None:
        """记录 429 后的冷却截止时间（面板据此显示倒计时）。"""
        self._rate_limited_until = time.time() + cooldown

    def cooldown_seconds(self) -> int:
        if self._rate_limited_until is None:
            return 0
        return max(0, int(self._rate_limited_until - time.time()))

    def apply_rate_setting(self) -> None:
        """把 `rate_limit` 设置应用到限速器；非法值保持原速率。"""
        try:
            self.limiter.set_rate(float(self._settings.setting("rate_limit", 3)))
        except (TypeError, ValueError):
            pass
