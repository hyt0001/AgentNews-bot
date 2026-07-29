"""飞书长连接事件监听：接收消息 -> 触发问答 -> 回复。"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import OrderedDict
from datetime import date as date_cls

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

from app.config import settings
from app.feishu.cards import build_digest_card, build_empty_digest_card, build_markdown_card
from app.feishu.client import send_card
from app.store import get_kv, get_owner_open_id, latest_digest_articles, set_owner_open_id

logger = logging.getLogger("agentnews.listener")

WELCOME_TEXT = (
    "你好！我是你的 AI 新闻助手 🤖\n"
    "已经记住你的账号，之后每天会主动给你推送 AI 新闻摘要。\n"
    "现在也可以直接问我关于最近新闻的问题，比如「今天有哪些大模型相关的新闻」。\n"
    "任何时候想让我立刻抓一份最新新闻，直接说「发新闻」/「推送新闻」/「刷新新闻」就行～"
)

# 判断是不是"要看新闻"相关的问题——不管是明确要求推送（"发新闻"），还是泛泛地问"今天新闻是什么"，
# 都要求先实时抓取检查一遍有没有新内容，再回答，保证每次看到的都是当下最新的。
# 但如果是在追问已经看过的某一条具体新闻（"第二条讲讲"），就不应该重新抓取——那样会打乱编号对应关系，
# 应该原样基于已有的那份推送记录回答。
_NEWS_NOUNS = ("新闻", "资讯", "快讯")
_ORDINAL_RE = re.compile(r"第\s*[一二三四五六七八九十百千0-9]+\s*[条篇个]")


def _wants_live_news(text: str) -> bool:
    if _ORDINAL_RE.search(text):
        return False
    return any(noun in text for noun in _NEWS_NOUNS)


def _reply(open_id: str, text: str) -> None:
    """统一的回复出口：一律用卡片承载，避免纯文本消息里 Markdown 语法原样显示成乱码。"""
    send_card(open_id, build_markdown_card(text))

# 飞书在处理耗时较长（比如等 LLM 回复）时，如果没有及时收到 ack 会重推同一个事件，
# 导致同一条消息被处理两次、回复两遍。这里用消息 message_id 做去重，只处理一次。
_MAX_SEEN = 500
_seen_message_ids: "OrderedDict[str, None]" = OrderedDict()
_seen_lock = threading.Lock()


def _already_processed(message_id: str) -> bool:
    with _seen_lock:
        if message_id in _seen_message_ids:
            return True
        _seen_message_ids[message_id] = None
        if len(_seen_message_ids) > _MAX_SEEN:
            _seen_message_ids.popitem(last=False)
        return False


def _extract_text(message) -> str:
    """从事件的 message.content（JSON字符串）中提取纯文本，非文本类型返回空字符串。"""
    if message.message_type != "text":
        return ""
    try:
        payload = json.loads(message.content)
    except (TypeError, ValueError):
        return ""
    return (payload.get("text") or "").strip()


def _handle_message(data: P2ImMessageReceiveV1) -> None:
    event = data.event
    message = event.message
    sender_open_id = event.sender.sender_id.open_id if event.sender and event.sender.sender_id else None

    if not sender_open_id:
        logger.warning("收到消息但无法解析 sender open_id，已忽略: %s", lark.JSON.marshal(data))
        return

    message_id = getattr(message, "message_id", None)
    if message_id and _already_processed(message_id):
        logger.info("检测到重复推送的事件（message_id=%s），已忽略", message_id)
        return

    known_owner = get_owner_open_id()
    if not known_owner:
        # 首次收到消息：把发送者绑定为 owner，方便后续主动推送。
        set_owner_open_id(sender_open_id)
        logger.info("已自动绑定 OWNER_OPEN_ID = %s（请记录到 .env 以便下次直接使用）", sender_open_id)
        _reply(sender_open_id, WELCOME_TEXT)
        return

    if sender_open_id != known_owner:
        logger.info("忽略来自非绑定用户 %s 的消息（本机器人仅为单人服务）", sender_open_id)
        return

    text = _extract_text(message)
    if not text:
        _reply(sender_open_id, "暂时只支持文本消息哦，换成文字问我试试～")
        return

    if _wants_live_news(text):
        logger.info("收到新闻相关问题，先实时抓取再回答: %s", text)
        _reply(sender_open_id, "收到～正在给你实时抓取检查最新的 AI 新闻，大概需要 20-40 秒，弄好了马上回你，稍等～")
        threading.Thread(target=_run_live_news_then_answer, args=(sender_open_id, text), daemon=True).start()
        return

    logger.info("收到问题: %s", text)
    try:
        from app.qa.service import answer  # 延迟导入，避免循环依赖

        reply = answer(sender_open_id, text)
    except Exception:  # noqa: BLE001
        logger.exception("生成回答时出错")
        reply = "抱歉，处理你的问题时出了点小差错，请稍后再试一次。"

    _reply(sender_open_id, reply)


def _resend_current_digest_card(open_id: str) -> None:
    """把"当前这一批"（latest_digest_articles）原样重新渲染成一张新闻卡片再推一遍，
    格式和每日定时推送的卡片完全一致（标题+导读+每条新闻的标题/摘要/来源），
    用于排序后发现内容和上一批完全一样时，仍然按用户要求重新发一遍卡片。"""
    rows = latest_digest_articles()
    news = [r for r in rows if r["digest_kind"] == "news"]
    papers = [r for r in rows if r["digest_kind"] == "paper"]
    if not news and not papers:
        send_card(open_id, build_empty_digest_card(date_cls.today()))
        return
    try:
        digest_date = date_cls.fromisoformat(rows[0]["digest_date"])
    except (TypeError, ValueError):
        digest_date = date_cls.today()
    intro = get_kv("last_digest_intro") or ""
    send_card(
        open_id,
        build_digest_card(
            digest_date, intro, news, papers or None, update_note="ℹ️ 本次未发现更重要的新内容，仍是上一次的榜单"
        ),
    )


def _run_live_news_then_answer(sender_open_id: str, question: str) -> None:
    """在后台线程里先跑一次完整流水线（抓取+重新排序，前 daily_top_n 条和上一批合并重排后，
    只有真正发生变化时才会顺带推一张新卡片），再回复用户原本的问题，避免阻塞长连接事件循环。

    按用户要求：这一轮如果因为内容变化已经推了新卡片，就不再重复处理（卡片已经在流水线里发出去了）；
    如果排序后发现和上一批完全一样（没有新卡片），则把"当前这一批"重新渲染成同样格式的卡片再发一遍，
    保证不管有没有变化，用户看到的始终是一张规范的新闻卡片（标题可点击、注明来源），而不是一段文字。"""
    try:
        from app.pipeline import run_daily_digest  # 延迟导入，避免循环依赖

        stats = run_daily_digest(push=True, push_empty=False)
        logger.info("实时抓取完成: %s", stats)

        if not (stats.get("push_succeeded") and stats.get("content_changed")):
            _resend_current_digest_card(sender_open_id)
    except Exception:  # noqa: BLE001
        logger.exception("实时抓取/回答失败")
        _reply(sender_open_id, "抱歉，这次抓取最新新闻时出了点问题，请稍后再试一次。")


def build_event_handler() -> lark.EventDispatcherHandler:
    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(_handle_message)
        .build()
    )


def run_forever() -> None:
    """启动长连接客户端，阻塞运行直至进程结束。"""
    settings.validate_for_listener()
    cli = lark.ws.Client(
        settings.feishu_app_id,
        settings.feishu_app_secret,
        event_handler=build_event_handler(),
        log_level=lark.LogLevel.INFO,
    )
    logger.info("正在启动飞书长连接监听...")
    cli.start()
