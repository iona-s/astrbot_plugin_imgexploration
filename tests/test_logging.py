from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_imgexploration.core import utils
from astrbot_plugin_imgexploration.core.image_context import ImageContextManager
from astrbot_plugin_imgexploration.core.models import (
    ExplorationResult,
    ProviderSearchError,
    SearchResultItem,
)
from astrbot_plugin_imgexploration.core.providers.google_lens_strategy import (
    GoogleLensStrategy,
)
from astrbot_plugin_imgexploration.core.providers.sauce_nao_strategy import (
    SauceNaoStrategy,
)
from astrbot_plugin_imgexploration.core.service import ImgExplorationService

from .helpers import FakeEvent, PluginTestCase


def _logged_text(*loggers: Mock) -> str:
    return " ".join(
        str(arg)
        for logger in loggers
        for call in logger.mock_calls
        for arg in call.args
    )


class _UrlLeakingSession:
    """Raise errors whose text embeds the request URL, like aiohttp may do."""

    def get(self, url: str, **kwargs):
        params = kwargs.get("params")
        if params:
            url = f"{url}?api_key={params['api_key']}"
        raise RuntimeError(f"request failed: {url}")


class _ProxyFailingSession:
    """Raise errors whose text embeds the proxy URL, like aiohttp proxy errors."""

    def _fail(self, *args, **kwargs):
        raise RuntimeError(
            "407, message='Proxy Authentication Required', "
            "url='http://proxy-user:proxy-secret@proxy.example:7890'"
        )

    get = post = _fail


class _CatboxErrorResponse:
    status = 412

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def text(self, errors: str = "strict") -> str:
        return "No files given.\n" + "x" * 300


class LoggingPolicyTests(PluginTestCase):
    image_url = (
        "https://image.example/source.jpg?"
        "fileid=long-signed-image-identifier&rkey=private-access-parameter"
    )

    def test_image_capture_logs_full_url_at_debug(self) -> None:
        manager = ImageContextManager()
        event = SimpleNamespace(session_id="session-1")

        with patch(
            "astrbot_plugin_imgexploration.core.image_context.logger.debug"
        ) as log_debug:
            manager.add_image(event, self.image_url)

        self.assertIn(self.image_url, str(log_debug.call_args.args[0]))

    async def test_llm_search_logs_url_only_at_debug(self) -> None:
        item = SearchResultItem(
            title="Result",
            url="https://result.example/page",
        )
        service = SimpleNamespace(
            get_available_strategies=Mock(return_value=["saucenao"]),
            resolve_strategy_names=Mock(return_value=([object()], [])),
            explore=AsyncMock(return_value=ExplorationResult(items=[item])),
        )
        plugin = self.make_plugin(service)
        plugin.strategies = [object()]
        plugin.config = {"ai_behavior": {"llm_tool_response_mode": "results_only"}}
        image_context = SimpleNamespace(
            get_image_by_id=Mock(return_value=self.image_url),
            get_image_by_index=Mock(),
        )
        event = FakeEvent([])

        with (
            patch(
                "astrbot_plugin_imgexploration.main.get_image_context_manager",
                return_value=image_context,
            ),
            patch(
                "astrbot_plugin_imgexploration.main.get_search_image",
                new=AsyncMock(return_value=self.image_url),
            ),
            patch("astrbot_plugin_imgexploration.main.logger.info") as log_info,
            patch("astrbot_plugin_imgexploration.main.logger.debug") as log_debug,
            patch(
                "astrbot_plugin_imgexploration.core.result_sender.send_search_results",
                new=AsyncMock(),
            ) as send_results,
        ):
            await plugin.tool_search_image(event, image_id="image-1")

        info_messages = " ".join(str(call.args[0]) for call in log_info.call_args_list)
        debug_messages = " ".join(
            str(call.args[0]) for call in log_debug.call_args_list
        )
        self.assertNotIn(self.image_url, info_messages)
        self.assertNotIn(self.image_url[:50], info_messages)
        self.assertIn(self.image_url, debug_messages)
        service.explore.assert_awaited_once_with(
            self.image_url,
            strategy_names=None,
            download_thumbnails=True,
        )
        send_results.assert_awaited_once_with(
            event, [item], image_host=plugin.image_host
        )

    async def test_service_logs_url_only_at_debug(self) -> None:
        strategy = SimpleNamespace(
            get_service_name=Mock(return_value="SauceNAO"),
            search=AsyncMock(return_value=[]),
        )
        service = ImgExplorationService([strategy])

        with (
            patch("astrbot_plugin_imgexploration.core.service.logger.info") as log_info,
            patch(
                "astrbot_plugin_imgexploration.core.service.logger.debug"
            ) as log_debug,
        ):
            await service.explore(self.image_url)

        info_messages = " ".join(str(call.args[0]) for call in log_info.call_args_list)
        debug_messages = " ".join(
            str(call.args[0]) for call in log_debug.call_args_list
        )
        self.assertIn("SauceNAO", info_messages)
        self.assertNotIn(self.image_url, info_messages)
        self.assertNotIn(self.image_url[:50], info_messages)
        self.assertIn(self.image_url, debug_messages)
        strategy.search.assert_awaited_once_with(self.image_url)

    def test_proxy_log_omits_credentials(self) -> None:
        original_proxy = utils.get_proxy_url()
        self.addCleanup(utils.set_proxy_url, original_proxy)

        with patch.object(utils, "logger") as logger:
            utils.set_proxy_url("http://proxy-user:proxy-secret@proxy.example:7890")

        logged = _logged_text(logger)
        self.assertIn("http://proxy.example:7890", logged)
        self.assertNotIn("proxy-user", logged)
        self.assertNotIn("proxy-secret", logged)
        self.assertEqual(
            utils.get_proxy_url(),
            "http://proxy-user:proxy-secret@proxy.example:7890",
        )

    async def test_google_lens_errors_do_not_log_api_keys(self) -> None:
        api_keys = ["serpapi-secret-one", "serpapi-secret-two"]
        service = ImgExplorationService([GoogleLensStrategy(api_keys=api_keys)])

        with (
            patch(
                "astrbot_plugin_imgexploration.core.providers.google_lens_strategy.get_aiohttp_session",
                new=AsyncMock(return_value=_UrlLeakingSession()),
            ),
            patch(
                "astrbot_plugin_imgexploration.core.providers.google_lens_strategy.logger"
            ) as provider_logger,
            patch(
                "astrbot_plugin_imgexploration.core.service.logger"
            ) as service_logger,
        ):
            result = await service.explore(self.image_url)

        logged = _logged_text(provider_logger, service_logger)
        self.assertTrue(result.all_failed)
        self.assertIn("RuntimeError", logged)
        for api_key in api_keys:
            self.assertNotIn(api_key, logged)

    async def test_saucenao_errors_do_not_log_api_key_or_source(self) -> None:
        strategy = SauceNaoStrategy(api_key="saucenao-secret-key")
        service = ImgExplorationService([strategy])

        with (
            patch(
                "astrbot_plugin_imgexploration.core.providers.sauce_nao_strategy.get_aiohttp_session",
                new=AsyncMock(return_value=_UrlLeakingSession()),
            ),
            patch(
                "astrbot_plugin_imgexploration.core.providers.sauce_nao_strategy.logger"
            ) as provider_logger,
            patch(
                "astrbot_plugin_imgexploration.core.service.logger"
            ) as service_logger,
        ):
            result = await service.explore(self.image_url)
            with self.assertRaises(ProviderSearchError):
                await strategy.search("base64://private-image-content")
            with self.assertRaises(ProviderSearchError):
                await strategy.search("file:///a.png")

        logged = _logged_text(provider_logger, service_logger)
        self.assertTrue(result.all_failed)
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("saucenao-secret-key", logged)
        self.assertIn("base64://pri***ontent", logged)
        self.assertNotIn("private-image-content", logged)
        self.assertIn("file:/***", logged)
        self.assertNotIn("a.png", logged)

    def test_invalid_proxy_url_falls_back_to_direct_connection(self) -> None:
        original_proxy = utils.get_proxy_url()
        self.addCleanup(utils.set_proxy_url, original_proxy)
        utils.set_proxy_url("http://127.0.0.1:7890")

        with patch.object(utils, "logger") as logger:
            utils.set_proxy_url("http://proxy-user:proxy-secret@[::1")

        self.assertIsNone(utils.get_proxy_url())
        self.assertNotIn("proxy-secret", _logged_text(logger))

    async def test_shared_network_errors_do_not_log_proxy_credentials(self) -> None:
        with (
            patch.object(
                utils,
                "get_aiohttp_session",
                new=AsyncMock(return_value=_ProxyFailingSession()),
            ),
            patch.object(utils, "logger") as logger,
        ):
            self.assertIsNone(
                await utils.download_bytes("https://thumb.example/image.jpg")
            )
            self.assertIsNone(await utils.upload_image(b"image"))

        logged = _logged_text(logger)
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("proxy-secret", logged)

    async def test_catbox_failure_logs_status_and_truncated_response(self) -> None:
        session = SimpleNamespace(post=lambda *args, **kwargs: _CatboxErrorResponse())

        with (
            patch.object(
                utils, "get_aiohttp_session", new=AsyncMock(return_value=session)
            ),
            patch.object(utils, "logger") as logger,
        ):
            self.assertIsNone(await utils.upload_image(b"image"))

        logged = _logged_text(logger)
        self.assertIn("HTTP 412", logged)
        self.assertIn("No files given.", logged)
        self.assertNotIn("x" * 100, logged)

    async def test_credential_urls_are_redacted_in_logs(self) -> None:
        telegram_file_url = (
            "https://api.telegram.org/file/bot123456789:"
            "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ/photos/file_1.jpg"
        )
        bot_key_part = "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ"
        failing = SimpleNamespace(
            get_service_name=lambda: "SauceNAO",
            search=AsyncMock(
                side_effect=ProviderSearchError(f"failed {telegram_file_url}")
            ),
        )
        with (
            patch(
                "astrbot_plugin_imgexploration.core.image_context.logger"
            ) as ctx_logger,
            patch(
                "astrbot_plugin_imgexploration.core.service.logger"
            ) as service_logger,
        ):
            ImageContextManager().add_image(FakeEvent([]), telegram_file_url)
            service = ImgExplorationService([failing])
            await service.explore(telegram_file_url)
            await service.explore("https://image.example/public.jpg")

        encoded = utils._sanitize_url_for_logging(
            "https://saucenao.com/search.php?url=https%3A%2F%2Fapi.telegram.org"
            "%2Ffile%2Fbot123456789%3AAAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ%2Fa.jpg"
        )
        logged = _logged_text(ctx_logger, service_logger) + encoded
        self.assertNotIn(bot_key_part, logged)
