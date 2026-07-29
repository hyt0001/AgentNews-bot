"""构建飞书互动卡片消息（用于每日新闻摘要）。"""
from __future__ import annotations

import sqlite3
from datetime import date


def _display_title(row) -> str:
    try:
        return row["title_zh"] or row["title"]
    except (IndexError, KeyError):
        return row["title"]


def _render_items(lines: list[str], articles, start: int = 1) -> int:
    i = start
    for row in articles:
        title = _display_title(row)
        url = row["url"]
        source = row["source"]
        summary = row["llm_summary"] or (row["raw_summary"] or "")[:80]
        lines.append(f"**{i}. [{title}]({url})**")
        lines.append(f"{summary}")
        lines.append(f"来源：{source}")
        lines.append("")
        i += 1
    return i


def build_digest_card(
    digest_date: date,
    intro: str,
    articles: list[sqlite3.Row],
    papers: list[sqlite3.Row] | None = None,
    update_note: str | None = None,
) -> dict:
    """构建一张飞书卡片（模板 2.0 schema），列出当日AI要闻（按重要性排序），
    仅当传入 papers 且非空时，才会额外展示一个独立的论文小节（默认不展示，只推送新闻）。
    update_note 用于提示这一批和上一批相比有没有更新（比如"本次有3条新闻更新"/
    "本次未发现更重要的新内容"），显示在导读下方。"""
    lines: list[str] = [intro]
    if update_note:
        lines.append(f"*{update_note}*")
    lines.append("")
    next_index = _render_items(lines, articles, start=1)

    if papers:
        lines.append("---")
        lines.append("**📄 值得关注的论文**")
        lines.append("")
        _render_items(lines, papers, start=1)
        _ = next_index  # 论文单独编号，不接着新闻往下排

    lines.append("💬 直接回复本对话即可追问任意一条内容的细节～")

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"🗞️ {digest_date.strftime('%Y-%m-%d')} AI 新闻速览"},
            "template": "blue",
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": "\n".join(lines),
                }
            ]
        },
    }


def build_markdown_card(content: str) -> dict:
    """把一段 Markdown 文本包装成互动卡片。用于问答回复——飞书的纯文本消息不会渲染
    Markdown（**加粗**、[链接](url)、编号列表等都会原样显示成一堆符号），必须用卡片承载才能正常显示。"""
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": content,
                }
            ]
        },
    }


def build_empty_digest_card(digest_date: date) -> dict:
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"🗞️ {digest_date.strftime('%Y-%m-%d')} AI 新闻速览"},
            "template": "grey",
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": "今天暂时没有抓到新的AI相关资讯，晚点再看看～",
                }
            ]
        },
    }
