from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from astrbot_plugin_imgexploration.core.image_host import ImageHost
from astrbot_plugin_imgexploration.core.image_wait import ImageWaitCoordinator
from astrbot_plugin_imgexploration.core.search_cooldown import SearchCooldown
from astrbot_plugin_imgexploration.main import ImgExplorationPlugin


def use_isolated_astrbot_temp_dir(test_case: unittest.TestCase) -> Path:
    """为测试提供独立的 AstrBot 临时目录，避免读写真实运行数据."""
    temp_dir = tempfile.TemporaryDirectory()
    test_case.addCleanup(temp_dir.cleanup)
    temp_root = Path(temp_dir.name) / "temp"
    temp_root.mkdir()
    patcher = patch(
        "astrbot_plugin_imgexploration.core.utils.get_astrbot_temp_path",
        return_value=str(temp_root),
    )
    patcher.start()
    test_case.addCleanup(patcher.stop)
    return temp_root


class FakeEvent:
    def __init__(
        self,
        timeline: list[tuple[str, object]],
        *,
        message_str: str = "搜图",
        messages: list[object] | None = None,
        unified_msg_origin: str = "test:group:1",
        sender_id: str = "user-1",
        is_command: bool | None = None,
        raw_message: object | None = None,
        message_id: str = "message-1",
        platform_name: str = "aiocqhttp",
        is_admin: bool = False,
        self_id: str = "bot-self",
    ) -> None:
        self.timeline = timeline
        self._is_admin = is_admin
        self._self_id = self_id
        self.message_str = message_str
        self._messages = messages or []
        self.unified_msg_origin = unified_msg_origin
        self._sender_id = sender_id
        self._platform_name = platform_name
        self.message_obj = SimpleNamespace(
            message_id=message_id,
            raw_message=raw_message,
        )
        self._stopped = False
        self._extras: dict[str, object] = {}
        if is_command is None:
            parts = message_str.strip().split(maxsplit=1)
            is_command = bool(parts) and parts[0] == "搜图"
        self.is_at_or_wake_command = is_command

    def get_messages(self) -> list[object]:
        return self._messages

    def set_extra(self, key: str, value: object) -> None:
        self._extras[key] = value

    def get_extra(self, key: str, default: object = None) -> object:
        return self._extras.get(key, default)

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_platform_name(self) -> str:
        return self._platform_name

    def is_admin(self) -> bool:
        return self._is_admin

    def get_self_id(self) -> str:
        return self._self_id

    @staticmethod
    def plain_result(text: str) -> str:
        return text

    async def send(self, message: object) -> None:
        self.timeline.append(("send", message))

    def stop_event(self) -> None:
        self._stopped = True
        self.timeline.append(("stop", None))

    def is_stopped(self) -> bool:
        return self._stopped


class PluginTestCase(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def make_plugin(service: object) -> ImgExplorationPlugin:
        plugin = object.__new__(ImgExplorationPlugin)
        plugin.service = service
        plugin._image_wait = ImageWaitCoordinator(
            60,
            clock=Mock(return_value=0.0),
        )
        plugin._search_cooldown = SearchCooldown(0)
        plugin.image_host = ImageHost()
        return plugin
