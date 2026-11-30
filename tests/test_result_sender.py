"""搜索结果发送与降级契约测试"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from astrbot.core.message.components import Image, Nodes, Plain
from astrbot_plugin_imgexploration.core.image_host import build_image_host
from astrbot_plugin_imgexploration.core.models import SearchResultItem
from astrbot_plugin_imgexploration.core.result_sender import send_search_results


class GatewayRejected(RuntimeError):
    """模拟网关明确拒绝：aiocqhttp 的 ActionFailed 带 retcode."""

    retcode = 100


def make_item(**overrides: object) -> SearchResultItem:
    values = {
        "title": "示例标题",
        "url": "https://source.example/page",
        "source": "SauceNAO",
        "similarity": "92%",
        "domain": "source.example",
        "thumbnail": "https://source.example/thumb.jpg",
    }
    values.update(overrides)
    return SearchResultItem(**values)


def make_event(
    platform: str,
    side_effect: object = None,
    bot: object = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        get_platform_name=Mock(return_value=platform),
        get_self_id=Mock(return_value="10001"),
        chain_result=Mock(side_effect=lambda chain: chain),
        plain_result=Mock(side_effect=lambda text: text),
        send=AsyncMock(side_effect=side_effect),
        bot=bot,
    )


def get_nodes(payload: object) -> list[object]:
    assert isinstance(payload, list)
    assert len(payload) == 1
    forward = payload[0]
    assert isinstance(forward, Nodes)
    return forward.nodes


def get_plain_texts(components: list[object]) -> list[str]:
    return [comp.text for comp in components if isinstance(comp, Plain)]


class ResultSenderContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_episode_details_survive_all_delivery_paths(self) -> None:
        description = "第2集\n文件内时间点: 01:23"
        for platform, errors in (
            ("aiocqhttp", None),
            ("other", None),
            ("other", [GatewayRejected("rejected"), None]),
        ):
            with self.subTest(platform=platform, errors=errors):
                event = make_event(platform, errors)
                await send_search_results(event, [make_item(description=description)])
                payload = event.send.await_args.args[0]
                if isinstance(payload, str):
                    text = payload
                elif platform == "aiocqhttp":
                    text = "".join(get_plain_texts(get_nodes(payload)[0].content))
                else:
                    text = "".join(get_plain_texts(payload))
                self.assertIn(description, text)

    async def test_aiocqhttp_sends_forward_message_with_all_result_fields(
        self,
    ) -> None:
        event = make_event("aiocqhttp")
        item = make_item(thumbnail="", thumbnail_bytes=b"thumbnail")

        await send_search_results(event, [item])

        event.send.assert_awaited_once()
        nodes = get_nodes(event.send.await_args.args[0])
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].uin, "10001")
        texts = get_plain_texts(nodes[0].content)
        self.assertEqual(texts[0], "1. 示例标题")
        self.assertIn("来源: SauceNAO", texts[1])
        self.assertIn("相似度: 92%", texts[2])
        self.assertIn("域名: source.example", texts[3])
        self.assertIn("链接: https://source.example/page", texts[-1])
        images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].file.startswith("base64://"))

    async def test_forward_uses_self_hosted_image_link(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(
                {
                    "image_host": {
                        "enable": True,
                        "directory": directory,
                        "public_base_url": "http://img.example",
                    }
                }
            )
            event = make_event("aiocqhttp")
            item = make_item(thumbnail="", thumbnail_bytes=b"\xff\xd8\xffjpeg")

            await send_search_results(event, [item], image_host)

            nodes = get_nodes(event.send.await_args.args[0])
            images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
            self.assertEqual(len(images), 1)
            name = images[0].file.rsplit("/", 1)[-1]
            self.assertEqual(images[0].file, f"http://img.example/{name}")
            self.assertTrue((Path(directory) / name).is_file())

    async def test_forward_falls_back_to_base64_when_image_host_fails(
        self,
    ) -> None:
        with TemporaryDirectory() as directory:
            blocker = Path(directory) / "blocked"
            blocker.write_text("not a directory", encoding="utf-8")
            image_host = build_image_host(
                {
                    "image_host": {
                        "enable": True,
                        "directory": str(blocker / "images"),
                        "public_base_url": "http://img.example",
                    }
                }
            )
            event = make_event("aiocqhttp")
            item = make_item(
                thumbnail="https://source.example/remote-thumb.jpg",
                thumbnail_bytes=b"\xff\xd8\xffjpeg",
            )

            await send_search_results(event, [item], image_host)

            nodes = get_nodes(event.send.await_args.args[0])
            images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
            self.assertEqual(len(images), 1)
            self.assertTrue(images[0].file.startswith("base64://"))

    async def test_forward_retry_drops_images_without_published_url(
        self,
    ) -> None:
        event = make_event("aiocqhttp", [GatewayRejected("rejected"), None])
        items = [
            make_item(source="Ascii2d"),
            make_item(
                title="第二条目",
                url="https://other.example/page",
                thumbnail="",
                thumbnail_bytes=b"thumbnail",
            ),
        ]

        await send_search_results(event, items)

        self.assertEqual(event.send.await_count, 2)
        retry_nodes = get_nodes(event.send.await_args_list[1].args[0])
        for node in retry_nodes:
            self.assertNotIn(
                Image,
                [type(comp) for comp in node.content],
            )
            texts = get_plain_texts(node.content)
            self.assertIn("链接:", texts[-1])

    async def test_forward_retry_keeps_published_images(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(
                {
                    "image_host": {
                        "enable": True,
                        "directory": directory,
                        "public_base_url": "http://img.example",
                    }
                }
            )
            event = make_event("aiocqhttp", [GatewayRejected("rejected"), None])
            items = [
                make_item(thumbnail="https://encrypted-tbn0.gstatic.com/thumb.jpg"),
                make_item(
                    title="第二条目",
                    url="https://other.example/page",
                    thumbnail="",
                    thumbnail_bytes=b"\xff\xd8\xffthumbnail",
                ),
            ]

            await send_search_results(event, items, image_host)

            self.assertEqual(event.send.await_count, 2)
            retry_nodes = get_nodes(event.send.await_args_list[1].args[0])
            self.assertNotIn(
                Image,
                [type(comp) for comp in retry_nodes[0].content],
            )
            images = [
                comp for comp in retry_nodes[1].content if isinstance(comp, Image)
            ]
            self.assertEqual(len(images), 1)
            self.assertTrue(images[0].file.startswith("http://img.example/"))

    async def test_forward_uses_qq_uploaded_image_url(self) -> None:
        bot = SimpleNamespace(call_action=AsyncMock())
        bot.call_action.side_effect = [
            {"message_id": 42},
            {
                "message": [
                    {
                        "type": "image",
                        "data": {
                            "url": "https://multimedia.nt.qq.com.cn/download?fileid=1"
                        },
                    }
                ]
            },
            None,
        ]
        event = make_event("aiocqhttp", bot=bot)
        item = make_item(thumbnail="", thumbnail_bytes=b"\xff\xd8\xffjpeg")

        await send_search_results(event, [item])

        nodes = get_nodes(event.send.await_args.args[0])
        images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
        self.assertEqual(len(images), 1)
        self.assertEqual(
            images[0].file,
            "https://multimedia.nt.qq.com.cn/download?fileid=1",
        )
        actions = [call.args[0] for call in bot.call_action.call_args_list]
        self.assertEqual(actions, ["send_private_msg", "get_msg", "delete_msg"])
        self.assertEqual(bot.call_action.call_args_list[0].kwargs["user_id"], 10001)

    async def test_forward_falls_back_when_qq_upload_fails(self) -> None:
        bot = SimpleNamespace(call_action=AsyncMock(side_effect=RuntimeError("nope")))
        event = make_event("aiocqhttp", bot=bot)
        item = make_item(thumbnail="", thumbnail_bytes=b"\xff\xd8\xffjpeg")

        await send_search_results(event, [item])

        nodes = get_nodes(event.send.await_args.args[0])
        images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].file.startswith("base64://"))

    async def test_forward_prefers_local_urls_when_configured(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(
                {
                    "image_host": {
                        "enable": True,
                        "directory": directory,
                        "public_base_url": "http://img.example",
                        "prefer_local_urls": True,
                    }
                }
            )
            bot = SimpleNamespace(call_action=AsyncMock())
            event = make_event("aiocqhttp", bot=bot)
            item = make_item(thumbnail="", thumbnail_bytes=b"\xff\xd8\xffjpeg")

            await send_search_results(event, [item], image_host)

            nodes = get_nodes(event.send.await_args.args[0])
            images = [comp for comp in nodes[0].content if isinstance(comp, Image)]
            self.assertEqual(len(images), 1)
            self.assertTrue(images[0].file.startswith("http://img.example/"))
            bot.call_action.assert_not_called()

    async def test_forward_fills_missing_qq_urls_from_image_host(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(
                {
                    "image_host": {
                        "enable": True,
                        "directory": directory,
                        "public_base_url": "http://img.example",
                    }
                }
            )
            bot = SimpleNamespace(call_action=AsyncMock())
            bot.call_action.side_effect = [
                {"message_id": 7},
                {
                    "message": [
                        {
                            "type": "image",
                            "data": {
                                "url": "https://multimedia.nt.qq.com.cn/download?fileid=1"
                            },
                        },
                        {"type": "image", "data": {"url": ""}},
                    ]
                },
                None,
            ]
            event = make_event("aiocqhttp", bot=bot)
            items = [
                make_item(thumbnail="", thumbnail_bytes=b"\xff\xd8\xffone"),
                make_item(
                    title="第二条目",
                    url="https://other.example/page",
                    thumbnail="",
                    thumbnail_bytes=b"\xff\xd8\xfftwo",
                ),
            ]

            await send_search_results(event, items, image_host)

            nodes = get_nodes(event.send.await_args.args[0])
            first = [comp for comp in nodes[0].content if isinstance(comp, Image)]
            second = [comp for comp in nodes[1].content if isinstance(comp, Image)]
            self.assertTrue(
                first[0].file.startswith("https://multimedia.nt.qq.com.cn/")
            )
            self.assertTrue(second[0].file.startswith("http://img.example/"))

    async def test_ambiguous_forward_failure_does_not_duplicate(self) -> None:
        event = make_event("aiocqhttp", [RuntimeError("connection lost"), None])

        await send_search_results(event, [make_item(thumbnail="")])

        # 回执丢失时消息可能已经送达，只发一次，不再降级重发
        self.assertEqual(event.send.await_count, 1)

    async def test_forward_failure_without_removable_image_uses_normal_chain(
        self,
    ) -> None:
        event = make_event("aiocqhttp", [GatewayRejected("rejected"), None])

        await send_search_results(event, [make_item(thumbnail="")])

        self.assertEqual(event.send.await_count, 2)
        get_nodes(event.send.await_args_list[0].args[0])
        normal_payload = event.send.await_args_list[1].args[0]
        self.assertIsInstance(normal_payload, list)
        self.assertFalse(any(isinstance(comp, Nodes) for comp in normal_payload))
        normal_text = "".join(get_plain_texts(normal_payload))
        self.assertIn("1. 示例标题", normal_text)
        self.assertIn("链接: https://source.example/page", normal_text)

    async def test_normal_failure_uses_plain_text_with_titles_and_urls(self) -> None:
        event = make_event(
            "aiocqhttp",
            [GatewayRejected("forward rejected"), RuntimeError("chain rejected"), None],
        )
        items = [
            make_item(thumbnail=""),
            make_item(
                title="第二条目",
                url="https://other.example/page",
                domain=None,
                thumbnail="",
            ),
        ]

        await send_search_results(event, items)

        self.assertEqual(event.send.await_count, 3)
        text = event.send.await_args_list[2].args[0]
        self.assertIsInstance(text, str)
        self.assertIn("1. 示例标题", text)
        self.assertIn("2. 第二条目", text)
        self.assertIn("链接: https://source.example/page", text)
        self.assertIn("链接: https://other.example/page", text)
        self.assertIn("来源: SauceNAO", text)
        self.assertIn("相似度: 92%", text)
        self.assertIn("域名: source.example", text)
        self.assertIn("\n---\n", text)
        self.assertFalse(text.endswith("---"))

    async def test_results_without_url_omit_link_line(self) -> None:
        item = make_item(url="")

        for platform, side_effect in (
            ("aiocqhttp", None),
            ("telegram", None),
            ("telegram", [GatewayRejected("rejected"), None]),
        ):
            with self.subTest(platform=platform, plain_text=side_effect is not None):
                event = make_event(platform, side_effect)

                await send_search_results(event, [item])

                payload = event.send.await_args.args[0]
                if isinstance(payload, str):
                    text = payload
                elif platform == "aiocqhttp":
                    text = "".join(get_plain_texts(get_nodes(payload)[0].content))
                else:
                    text = "".join(get_plain_texts(payload))
                self.assertIn("示例标题", text)
                self.assertNotIn("链接", text)

    async def test_non_aiocqhttp_sends_normal_chain_directly(self) -> None:
        event = make_event("telegram")

        await send_search_results(event, [make_item()])

        event.send.assert_awaited_once()
        payload = event.send.await_args.args[0]
        self.assertIsInstance(payload, list)
        self.assertFalse(any(isinstance(comp, Nodes) for comp in payload))
        text = "".join(get_plain_texts(payload))
        self.assertIn("1. 示例标题", text)
        self.assertIn("链接: https://source.example/page", text)
