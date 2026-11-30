"""搜索结果消息构造与发送降级"""

from __future__ import annotations

import base64
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.core.message.components import Image, Node, Nodes, Plain

from .image_host import ImageHost
from .models import SearchResultItem
from .utils import is_aiocqhttp_platform


async def send_search_results(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    image_host: ImageHost | None = None,
) -> None:
    """发送搜索结果.

    根据平台选择发送方式:
    - aiocqhttp: 使用合并转发消息
    - 其他平台: 使用单条消息链

    Args:
        event: 消息事件
        items: 搜索结果列表
        image_host: 自建图床；提供时转发节点改用其公网链接，base64 图片在转发中不会上传
    """
    if is_aiocqhttp_platform(event):
        image_urls = await _publish_forward_images(image_host, items)
        try:
            await send_forward_message(event, items, image_urls)
            return
        except Exception as e:
            logger.warning(f"[ImgExploration] 合并转发发送失败，降级为普通消息: {e}")

    try:
        await send_normal_message(event, items)
    except Exception as e:
        logger.error(f"[ImgExploration] 普通消息发送失败，降级为纯文本: {e}")
        await send_plain_text_message(event, items)


async def _publish_forward_images(
    image_host: ImageHost | None,
    items: list[SearchResultItem],
) -> dict[int, str]:
    """把缩略图写入自建图床，返回 下标 -> 公网地址."""
    if image_host is None or not image_host.enabled:
        return {}

    urls: dict[int, str] = {}
    for index, item in enumerate(items):
        # 只有已下载的缩略图字节可以写入图床；远程缩略图保持原地址
        if not item.thumbnail_bytes:
            continue
        try:
            url = await image_host.publish(item.thumbnail_bytes)
        except Exception as exc:
            logger.warning(f"[ImgExploration] 自建图床发布图片失败: {exc}")
            continue
        if url:
            urls[index] = url
    return urls


def build_forward_content(
    idx: int,
    item: SearchResultItem,
    include_image: bool = True,
    image_url: str | None = None,
    allow_remote_image: bool = True,
) -> list[Any]:
    """构建单个转发节点内容，支持无图降级重试"""
    content: list[Any] = [Plain(f"{idx}. {item.title}")]

    if item.source:
        content.append(Plain(f"\n来源: {item.source}"))
    if item.similarity:
        content.append(Plain(f" | 相似度: {item.similarity}"))
    if item.domain:
        content.append(Plain(f"\n域名: {item.domain}"))
    if item.description:
        content.append(Plain(f"\n{item.description}"))

    if include_image:
        if image_url:
            content.append(Image(file=image_url))
        elif item.thumbnail_bytes:
            b64 = base64.b64encode(item.thumbnail_bytes).decode("ascii")
            content.append(Image(file=f"base64://{b64}"))
        elif allow_remote_image and item.thumbnail:
            # 远程缩略图需要接收端能下载，失败时整条转发消息会被拒绝
            content.append(Image(file=item.thumbnail))

    # 部分结果（如 SauceNAO 某些数据库）可能没有外部链接
    if item.url:
        content.append(Plain(f"\n链接: {item.url}"))
    return content


def _is_suspicious_forward_image(item: SearchResultItem) -> bool:
    """判定转发中可能触发失败的图片来源，优先处理 Ascii2d 结果"""
    source = (item.source or "").strip().lower()
    return source in {"ascii2d", "ascii2d search", "2d"} or "ascii2d" in source


def _forward_node(event: AstrMessageEvent, idx: int, content: list[Any]) -> Node:
    """构造一个转发节点"""
    return Node(
        name="搜图助手",
        uin=str(event.get_self_id() or "0"),
        content=content,
    )


def _build_forward_nodes(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    published: dict[int, str],
) -> list[Node]:
    """首次发送：保留全部缩略图"""
    return [
        _forward_node(
            event,
            idx,
            build_forward_content(idx, item, image_url=published.get(idx - 1)),
        )
        for idx, item in enumerate(items, start=1)
    ]


def _build_forward_retry_nodes(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    published: dict[int, str],
) -> tuple[list[Node], int]:
    """失败重试：只保留能被接收端直接取到的图片.

    可疑来源（如 Ascii2d）和只有远程地址、没有本地字节的缩略图都会移除，
    因为网关需要自己下载远程图片，下载失败会导致整条转发消息被拒绝。
    """
    nodes: list[Node] = []
    removed_count = 0
    for idx, item in enumerate(items, start=1):
        image_url = published.get(idx - 1)
        drop_image = _is_suspicious_forward_image(item) or not (
            image_url or item.thumbnail_bytes
        )
        if drop_image and (image_url or item.thumbnail_bytes or item.thumbnail):
            removed_count += 1
        nodes.append(
            _forward_node(
                event,
                idx,
                build_forward_content(
                    idx,
                    item,
                    include_image=not drop_image,
                    image_url=None if drop_image else image_url,
                    allow_remote_image=False,
                ),
            )
        )
    return nodes, removed_count


async def send_forward_message(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    image_urls: dict[int, str] | None = None,
) -> None:
    """使用合并转发消息发送结果 (aiocqhttp 平台).

    Args:
        event: 消息事件
        items: 搜索结果列表
        image_urls: 下标 -> 自建图床公网地址；缺失时回落为 base64 或远程缩略图
    """
    published = image_urls or {}
    nodes = _build_forward_nodes(event, items, published)
    if not nodes:
        return

    try:
        await event.send(event.chain_result([Nodes(nodes=nodes)]))
    except Exception as e:
        logger.warning(
            f"[ImgExploration] 转发消息发送失败，尝试移除可疑或需外网下载的图片重试: {e}"
        )

        retry_nodes, removed_count = _build_forward_retry_nodes(event, items, published)
        if removed_count == 0:
            logger.warning(
                "[ImgExploration] 未识别到可疑图片来源，保持原异常交由上层降级"
            )
            raise

        logger.info(
            f"[ImgExploration] 已移除 {removed_count} 张转发图片，保留其他图片后重试"
        )
        await event.send(event.chain_result([Nodes(nodes=retry_nodes)]))


async def send_normal_message(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
) -> None:
    """使用单条消息链发送结果 (非 aiocqhttp 平台).

    Args:
        event: 消息事件
        items: 搜索结果列表
    """
    # 构建消息链
    chain: list[Any] = []
    for idx, item in enumerate(items, start=1):
        # 标题
        chain.append(Plain(f"{idx}. {item.title}\n"))

        # 来源和相似度
        info_parts = []
        if item.source:
            info_parts.append(f"来源: {item.source}")
        if item.similarity:
            info_parts.append(f"相似度: {item.similarity}")
        if info_parts:
            chain.append(Plain(f"{' | '.join(info_parts)}\n"))
        if item.description:
            chain.append(Plain(f"{item.description}\n"))

        # 缩略图
        if item.thumbnail_bytes:
            b64 = base64.b64encode(item.thumbnail_bytes).decode("ascii")
            chain.append(Image(file=f"base64://{b64}"))
        elif item.thumbnail:
            chain.append(Image(file=item.thumbnail))
        # 链接；没有链接时仍保留换行，与分隔线隔开
        chain.append(Plain(f"\n链接: {item.url}\n" if item.url else "\n"))
        chain.append(Plain("---\n"))

    await event.send(event.chain_result(chain))


async def send_plain_text_message(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
) -> None:
    """发送纯文本兜底结果，确保在消息组件失败时仍能回复用户."""
    lines: list[str] = []
    for idx, item in enumerate(items, start=1):
        lines.append(f"{idx}. {item.title}")
        info_parts = []
        if item.source:
            info_parts.append(f"来源: {item.source}")
        if item.similarity:
            info_parts.append(f"相似度: {item.similarity}")
        if item.domain:
            info_parts.append(f"域名: {item.domain}")
        if info_parts:
            lines.append(" | ".join(info_parts))
        if item.description:
            lines.append(item.description)
        if item.url:
            lines.append(f"链接: {item.url}")
        if idx < len(items):
            lines.append("---")

    await event.send(event.plain_result("\n".join(lines)))
