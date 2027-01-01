"""多文字频道、消息与聊天附件 API 组件（P0 仅注册最小占位接口）。"""

from __future__ import annotations

from typing import Any, Dict

from shell.groupmesh.agent_bridge import MeshError
from shell.groupmesh.coordinator import MeshCoordinator


class ChatApi:
    """暴露频道、消息、未读与附件 API；具体持久化与同步由聊天组件实现。"""

    def __init__(self, coord: MeshCoordinator, rules: Any) -> None:
        self._coord = coord
        self._rules = rules

    def _not_implemented(self) -> Dict[str, Any]:
        def _act() -> Dict[str, Any]:
            raise MeshError('unsupported', 'M2 聊天能力尚未接入')

        return self._rules.run(_act)

    def list_channels(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def create_channel(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def update_channel(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def list_messages(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def send_message(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def mark_channel_read(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def chat_begin_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def chat_append_attachment_chunk(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def chat_finish_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def chat_abort_attachment_upload(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def fetch_chat_attachment(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def get_chat_attachment_status(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()

    def save_chat_attachment(self, opts: Any = None) -> Dict[str, Any]:
        return self._not_implemented()
