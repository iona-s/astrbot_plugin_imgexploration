"""搜索结果消息构造与发送降级"""

from __future__ import annotations

import asyncio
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
        image_urls = await _prepare_forward_images(event, items, image_host)
        try:
            await send_forward_message(event, items, image_urls)
            return
        except Exception as e:
            if not _is_definitive_send_failure(e):
                # 结果不确定（例如回执丢失）时重发会让用户看到两份结果
                logger.warning(
                    f"[ImgExploration] 合并转发发送结果不确定，跳过降级以免重复: {e}"
                )
                return
            logger.warning(f"[ImgExploration] 合并转发发送失败，降级为普通消息: {e}")

    try:
        await send_normal_message(event, items)
    except Exception as e:
        logger.error(f"[ImgExploration] 普通消息发送失败，降级为纯文本: {e}")
        await send_plain_text_message(event, items)


# OneBot 接口偶尔会一直不返回，超时按失败处理，避免整次回复被拖住
_QQ_ACTION_TIMEOUT_SECONDS = 15


def _is_definitive_send_failure(exc: Exception) -> bool:
    """判断发送失败是否来自网关的明确拒绝.

    超时、断连等情况下消息可能已经发出，此时重试或降级会产生重复消息。
    aiocqhttp 的 ActionFailed 带有 retcode，代表网关确实返回了失败。
    """
    return getattr(exc, "retcode", None) is not None


async def _prepare_forward_images(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    image_host: ImageHost | None,
) -> dict[int, str]:
    """准备转发节点使用的图片地址.

    默认优先走 QQ 自己的图床：合并转发节点内的图片由网关上传时会被拒绝
    （highway error_code=921），卡片里的图片显示「图片已过期」，而普通消息的
    图片上传正常。配置 prefer_local_urls 时先用自己的图床地址，缺失的条目再补 QQ。
    """
    host_ready = image_host is not None and image_host.enabled
    urls: dict[int, str] = {}
    if host_ready and image_host is not None and image_host.prefer_local_urls:
        urls.update(await _publish_forward_images(image_host, items))

    pending_qq = [
        index
        for index, item in enumerate(items)
        if item.thumbnail_bytes and index not in urls
    ]
    if pending_qq:
        urls.update(await _upload_forward_images_via_qq(event, items, pending_qq))

    if host_ready and image_host is not None and not image_host.prefer_local_urls:
        # QQ 只返回部分地址时，剩下的条目仍写进自建图床
        missing = [
            index
            for index, item in enumerate(items)
            if item.thumbnail_bytes and index not in urls
        ]
        if missing:
            urls.update(await _publish_forward_images(image_host, items, missing))
    return urls


async def _call_bot_action(call_action: Any, action: str, **payload: Any) -> Any:
    """调用 OneBot 接口；超时视为失败."""
    return await asyncio.wait_for(
        call_action(action, **payload), timeout=_QQ_ACTION_TIMEOUT_SECONDS
    )


async def _upload_forward_images_via_qq(
    event: AstrMessageEvent,
    items: list[SearchResultItem],
    indexes: list[int],
) -> dict[int, str]:
    """把缩略图发给机器人自己换取 QQ 图片地址，随后删除临时消息."""
    bot = getattr(event, "bot", None)
    call_action = getattr(bot, "call_action", None)
    self_id = str(event.get_self_id() or "")
    if call_action is None or not self_id.isdigit():
        return {}

    targets = [index for index in indexes if items[index].thumbnail_bytes]
    if not targets:
        return {}

    urls = await _upload_image_batch(call_action, self_id, items, targets)
    if urls:
        return urls

    # 一张不合法的图片会让整批上传失败，逐张重试尽量拿到可用地址
    for index in targets:
        urls.update(await _upload_image_batch(call_action, self_id, items, [index]))
    return urls


async def _upload_image_batch(
    call_action: Any,
    self_id: str,
    items: list[SearchResultItem],
    indexes: list[int],
) -> dict[int, str]:
    """把一批缩略图作为一条临时私聊消息发出，返回 QQ 分配的图片地址."""
    chain = [
        {
            "type": "image",
            "data": {
                "file": "base64://"
                + base64.b64encode(items[index].thumbnail_bytes or b"").decode("ascii")
            },
        }
        for index in indexes
    ]

    message_id = None
    try:
        sent = await _call_bot_action(
            call_action, "send_private_msg", user_id=int(self_id), message=chain
        )
        message_id = sent.get("message_id") if isinstance(sent, dict) else None
        if message_id is None:
            return {}
        fetched = await _call_bot_action(call_action, "get_msg", message_id=message_id)
    except Exception as e:
        logger.warning(f"[ImgExploration] 预上传转发缩略图失败，改用其他地址: {e}")
        return {}
    finally:
        if message_id is not None:
            await _delete_temp_message(call_action, message_id)

    return _map_qq_image_urls(fetched, indexes)


def _map_qq_image_urls(fetched: Any, indexes: list[int]) -> dict[int, str]:
    """从 get_msg 结果里按顺序取出图片地址."""
    segments = fetched.get("message") if isinstance(fetched, dict) else None
    if not isinstance(segments, list):
        return {}

    urls: list[str] = []
    for segment in segments:
        if not isinstance(segment, dict) or segment.get("type") != "image":
            continue
        data = segment.get("data")
        url = data.get("url") if isinstance(data, dict) else None
        urls.append(url if isinstance(url, str) else "")

    if len(urls) != len(indexes):
        return {}
    return {
        index: url
        for index, url in zip(indexes, urls, strict=False)
        if url.startswith("http")
    }


async def _delete_temp_message(call_action: Any, message_id: Any) -> None:
    """删除临时消息；失败只记日志，避免私聊里堆积图片却无人察觉."""
    try:
        await _call_bot_action(call_action, "delete_msg", message_id=message_id)
    except Exception as e:
        logger.warning(f"[ImgExploration] 删除临时缩略图消息失败: {e}")


async def _publish_forward_images(
    image_host: ImageHost | None,
    items: list[SearchResultItem],
    indexes: list[int] | None = None,
) -> dict[int, str]:
    """把缩略图写入自建图床，返回 下标 -> 公网地址."""
    if image_host is None or not image_host.enabled:
        return {}

    urls: dict[int, str] = {}
    for index in range(len(items)) if indexes is None else indexes:
        item = items[index]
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
        # 重试时只保留接收端能直接下载的图片；base64 在卡片里同样显示不出来
        drop_image = _is_suspicious_forward_image(item) or not image_url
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
        if not _is_definitive_send_failure(e):
            # 回执丢失时消息可能已经送达，重试会让用户看到两张卡片
            logger.warning(
                f"[ImgExploration] 转发消息发送结果不确定，跳过重试以免重复: {e}"
            )
            raise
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
