"""自建图床：把缩略图写入静态目录并返回公网地址."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from astrbot.api import logger

from .config import get_nested_config
from .constant import (
    DEFAULT_IMAGE_HOST_DIRECTORY,
    DEFAULT_IMAGE_HOST_ENABLE,
    DEFAULT_IMAGE_HOST_PREFER_LOCAL_URLS,
    DEFAULT_IMAGE_HOST_PUBLIC_BASE_URL,
)

# 文件名只保留内容摘要的前 32 位十六进制字符，便于宿主 Web 服务器用正则限定可访问路径
_FILENAME_DIGEST_LENGTH = 32

# 按文件头识别扩展名，避免把非图片内容写进公开目录
_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
)


def detect_image_suffix(data: bytes) -> str:
    """按文件头返回图片扩展名，不支持的格式返回空字符串."""
    for signature, suffix in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return suffix
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


class ImageHost:
    """把图片写入本地目录并返回公网链接.

    合并转发节点里的 base64 图片不会由 OneBot 上传，接收端只会显示「图片已过期」；
    转发中的图片必须是可以被接收端直接下载的 HTTP 地址。
    """

    def __init__(
        self,
        directory: str = "",
        public_base_url: str = "",
        prefer_local_urls: bool = False,
    ) -> None:
        """初始化图床；目录或公网前缀为空时图床不可用."""
        self._directory = Path(directory).expanduser() if directory else None
        self._public_base_url = public_base_url.rstrip("/")
        self.prefer_local_urls = prefer_local_urls
        self._warned = False

    @property
    def enabled(self) -> bool:
        """目录和公网前缀都配置后才生效，避免写出无法访问的地址."""
        return self._directory is not None and bool(self._public_base_url)

    async def publish(self, image_bytes: bytes) -> str | None:
        """写入图片并返回公网地址；未启用、格式不支持或写入失败时返回 None."""
        if not self.enabled or not image_bytes or self._directory is None:
            return None

        suffix = detect_image_suffix(image_bytes)
        if not suffix:
            return None

        digest = hashlib.sha256(image_bytes).hexdigest()[:_FILENAME_DIGEST_LENGTH]
        name = f"{digest}{suffix}"
        try:
            await asyncio.to_thread(self._write, self._directory / name, image_bytes)
        except OSError as exc:
            # 只提示一次，避免图床目录不可写时刷屏
            if not self._warned:
                self._warned = True
                logger.warning(f"[ImgExploration] 自建图床写入失败，跳过图片: {exc}")
            return None

        self._warned = False
        return f"{self._public_base_url}/{name}"

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        """原子写入，同一张图片重复出现时直接复用已有文件."""
        if path.exists() and path.stat().st_size == len(data):
            with contextlib.suppress(OSError):
                # 兼容旧版本写入的不可读文件
                os.chmod(path, 0o644)
                # 复用旧文件时刷新时间，避免清理任务把刚用到的图片删掉
                os.utime(path)

        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            # 目录可能被更严格的 umask 建成 0700，Web 服务器需要能进入
            os.chmod(path.parent, 0o755)  # noqa: S103
        handle_fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(handle_fd, "wb") as handle:
                handle.write(data)
            # mkstemp 生成的文件只有属主可读，Web 服务器需要读权限
            os.chmod(temp_name, 0o644)
            os.replace(temp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)
            raise


def build_image_host(config: dict[str, Any]) -> ImageHost:
    """按插件配置创建自建图床；配置不完整时返回不可用的实例."""
    enabled = get_nested_config(
        config, "image_host", "enable", default=DEFAULT_IMAGE_HOST_ENABLE
    )
    if enabled is not True:
        return ImageHost()

    directory = _get_setting(config, "directory", DEFAULT_IMAGE_HOST_DIRECTORY)
    base_url = _get_setting(
        config, "public_base_url", DEFAULT_IMAGE_HOST_PUBLIC_BASE_URL
    ).rstrip("/")
    if not directory or not base_url:
        logger.warning("[ImgExploration] 自建图床缺少目录或公网前缀，已跳过")
        return ImageHost()
    if not base_url.startswith(("http://", "https://")):
        logger.warning(
            "[ImgExploration] 自建图床公网前缀需以 http:// 或 https:// 开头，已跳过"
        )
        return ImageHost()
    prefer_local_urls = (
        get_nested_config(
            config,
            "image_host",
            "prefer_local_urls",
            default=DEFAULT_IMAGE_HOST_PREFER_LOCAL_URLS,
        )
        is True
    )
    return ImageHost(directory, base_url, prefer_local_urls)


def _get_setting(config: dict[str, Any], key: str, default: str) -> str:
    """读取图床配置中的字符串项，去掉首尾空白."""
    value = get_nested_config(config, "image_host", key, default=default)
    return value.strip() if isinstance(value, str) else default
