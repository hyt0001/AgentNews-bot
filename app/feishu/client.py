"""封装飞书自建应用的消息收发能力（基于官方 lark-oapi SDK）。"""
from __future__ import annotations

import json
import logging
import time
from typing import Optional

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
)
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import SSLError, Timeout

from app.config import settings

logger = logging.getLogger("agentnews.feishu.client")

# 这台机器访问境外/部分境内 HTTPS 站点时偶尔会出现 TLS 握手中断（EOF），飞书开放平台接口也不例外；
# 这类错误基本都是瞬时的网络抖动，重试一两次通常就能成功，不应该直接导致这次回复彻底失败。
_SEND_RETRY_TIMES = 3
_SEND_RETRY_DELAY_SECONDS = 1.5
_RETRIABLE_EXCEPTIONS = (SSLError, RequestsConnectionError, Timeout)

_client: Optional[lark.Client] = None


def get_client() -> lark.Client:
    global _client
    if _client is None:
        settings.validate_for_listener()
        _client = (
            lark.Client.builder()
            .app_id(settings.feishu_app_id)
            .app_secret(settings.feishu_app_secret)
            .log_level(lark.LogLevel.INFO)
            .build()
        )
    return _client


def _send(receive_id: str, receive_id_type: str, msg_type: str, content: str) -> None:
    request = (
        CreateMessageRequest.builder()
        .receive_id_type(receive_id_type)
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(receive_id)
            .msg_type(msg_type)
            .content(content)
            .build()
        )
        .build()
    )

    last_exc: Exception | None = None
    for attempt in range(1, _SEND_RETRY_TIMES + 1):
        try:
            response = get_client().im.v1.message.create(request)
        except _RETRIABLE_EXCEPTIONS as exc:
            last_exc = exc
            logger.warning(
                "发送飞书消息时遇到网络抖动（第 %d/%d 次尝试）: %s", attempt, _SEND_RETRY_TIMES, exc
            )
            if attempt < _SEND_RETRY_TIMES:
                time.sleep(_SEND_RETRY_DELAY_SECONDS)
            continue

        if not response.success():
            raise RuntimeError(
                f"飞书消息发送失败: code={response.code}, msg={response.msg}, "
                f"log_id={response.get_log_id()}"
            )
        return

    raise RuntimeError(f"飞书消息发送失败：连续 {_SEND_RETRY_TIMES} 次网络异常，最后一次错误: {last_exc}")


def send_text(receive_id: str, text: str, receive_id_type: str = "open_id") -> None:
    """发送纯文本消息。"""
    _send(receive_id, receive_id_type, "text", json.dumps({"text": text}, ensure_ascii=False))


def send_card(receive_id: str, card: dict, receive_id_type: str = "open_id") -> None:
    """发送互动卡片消息（card 为飞书卡片 JSON 结构）。"""
    _send(receive_id, receive_id_type, "interactive", json.dumps(card, ensure_ascii=False))


def send_to_owner_text(text: str) -> None:
    from app.store import get_owner_open_id

    open_id = get_owner_open_id()
    if not open_id:
        raise RuntimeError(
            "尚未获取到 OWNER_OPEN_ID：请先给机器人发一条消息完成绑定，"
            "或在 .env 中手动填写 OWNER_OPEN_ID。"
        )
    send_text(open_id, text)


def send_to_owner_card(card: dict) -> None:
    from app.store import get_owner_open_id

    open_id = get_owner_open_id()
    if not open_id:
        raise RuntimeError(
            "尚未获取到 OWNER_OPEN_ID：请先给机器人发一条消息完成绑定，"
            "或在 .env 中手动填写 OWNER_OPEN_ID。"
        )
    send_card(open_id, card)
