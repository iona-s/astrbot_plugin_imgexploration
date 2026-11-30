"""自建图床写入与复用契约测试"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from astrbot_plugin_imgexploration.core.image_host import build_image_host

JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"thumbnail"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"thumbnail"


def make_config(directory: str, base_url: str = "http://img.example") -> dict:
    return {
        "image_host": {
            "enable": True,
            "directory": directory,
            "public_base_url": base_url,
        }
    }


class ImageHostPublishTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_writes_content_addressed_file(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory))

            url = await image_host.publish(JPEG_BYTES)

            self.assertIsNotNone(url)
            assert url is not None
            name = url.rsplit("/", 1)[-1]
            self.assertRegex(name, r"^[0-9a-f]{32}\.jpg$")
            self.assertEqual(url, f"http://img.example/{name}")
            published = Path(directory) / name
            self.assertEqual(published.read_bytes(), JPEG_BYTES)
            if os.name == "posix":
                # 静态目录由 Web 服务器读取，文件必须对其他用户可读
                self.assertEqual(published.stat().st_mode & 0o777, 0o644)

    async def test_repeated_publish_reuses_same_file(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory))

            first = await image_host.publish(JPEG_BYTES)
            second = await image_host.publish(JPEG_BYTES)

            self.assertEqual(first, second)
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    async def test_different_images_get_distinct_names(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory))

            first = await image_host.publish(JPEG_BYTES)
            second = await image_host.publish(PNG_BYTES)

            self.assertNotEqual(first, second)
            self.assertTrue(str(second).endswith(".png"))
            self.assertEqual(len(list(Path(directory).iterdir())), 2)

    async def test_unsupported_content_is_skipped(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory))

            self.assertIsNone(await image_host.publish(b"not an image"))
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_disabled_host_does_not_write(self) -> None:
        with TemporaryDirectory() as directory:
            config = make_config(directory)
            config["image_host"]["enable"] = False
            image_host = build_image_host(config)

            self.assertFalse(image_host.enabled)
            self.assertIsNone(await image_host.publish(JPEG_BYTES))
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_reused_file_refreshes_cleanup_timestamp(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory))
            url = await image_host.publish(JPEG_BYTES)
            assert url is not None
            published = Path(directory) / url.rsplit("/", 1)[-1]
            old_mtime = 1_600_000_000
            os.utime(published, (old_mtime, old_mtime))

            await image_host.publish(JPEG_BYTES)

            # 复用时刷新时间，避免清理任务刚把要用的图片删掉
            self.assertGreater(published.stat().st_mtime, old_mtime)

    async def test_prefer_local_urls_is_read_from_config(self) -> None:
        with TemporaryDirectory() as directory:
            self.assertFalse(build_image_host(make_config(directory)).prefer_local_urls)

            config = make_config(directory)
            config["image_host"]["prefer_local_urls"] = True

            self.assertTrue(build_image_host(config).prefer_local_urls)

    async def test_configuration_without_public_base_url_stays_disabled(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory, base_url=""))

            self.assertFalse(image_host.enabled)
            self.assertIsNone(await image_host.publish(JPEG_BYTES))

    async def test_non_http_public_base_url_stays_disabled(self) -> None:
        with TemporaryDirectory() as directory:
            image_host = build_image_host(make_config(directory, base_url="ftp://x"))

            self.assertFalse(image_host.enabled)
