"""每日新闻处理流水线：抓取 -> 按重要性筛选排序 -> 生成摘要 -> 生成卡片 -> 推送。"""
from __future__ import annotations

import logging
import sqlite3
from datetime import date

from app.config import settings
from app.feishu.cards import build_digest_card, build_empty_digest_card
from app.feishu.client import send_to_owner_card
from app.news.fetcher import fetch_all
from app.news.sources import SOURCES
from app.news.summarizer import generate_digest_intro, pick_papers, rank_and_summarize_news
from app.store import articles_fetched_on_local_day, latest_batch_articles, mark_digest, set_article_summary, set_kv

logger = logging.getLogger("agentnews.pipeline")

_SOURCE_CATEGORY = {s.name: s.category for s in SOURCES}
_SOURCE_WEIGHT = {s.name: s.weight for s in SOURCES}

# 候选池改为“本地日历天”：隔天要清空重抓，避免把前一天傍晚的内容跨到次日。
# 同一天内多次触发时，会把“上一批当日榜单”也纳入候选池，支持排名随最新抓取更新。


def _category(row: sqlite3.Row) -> str:
    return _SOURCE_CATEGORY.get(row["source"], "news")


def _prefilter_key(row: sqlite3.Row):
    # 粗筛阶段仍用来源权重+抓取时间做一次初步截断，避免把成百条都丢给 LLM 做重要性排序；
    # 真正的"哪条最重要"交给后面的 LLM 判断，这里只是控制候选池规模。
    return (_SOURCE_WEIGHT.get(row["source"], 1), row["fetched_at"])


def _apply_summary(row: sqlite3.Row, summary: str | None, title_zh: str | None = None) -> dict:
    """把 LLM 生成的摘要/中文标题写回数据库，并返回一份可直接用于渲染卡片的字典。"""
    data = dict(row)
    if summary:
        set_article_summary(row["id"], summary, title_zh)
        data["llm_summary"] = summary
        if title_zh:
            data["title_zh"] = title_zh
    return data


def run_daily_digest(push: bool = True, push_empty: bool = True) -> dict:
    """执行一次完整的每日流水线：抓取新内容 -> 和"当前这一批"合并重新排序 -> 只保留前 daily_top_n 条
    -> （如果和上一批不一样）推送。返回统计信息，便于日志/手动调试查看。

    核心设计：每次都把"上一批还在榜上的新闻"和"这次新抓到的新闻"放在一起，交给 LLM 重新按重要性排序，
    只取前 daily_top_n 条——如果旧新闻依然是最重要的，会被再次选中（允许重复出现，这是预期行为），
    如果有更重要的新新闻，会自然挤掉不那么重要的旧新闻。这样不管一天内问多少次，每次看到的都是
    "当下最重要的 N 条"，而不会不断累加出几十条。

    push_empty=False 时，如果这次没有发现任何内容，就不发送"今天没抓到新闻"这种空卡片——用于被用户
    随口问一句"今天新闻是什么"就触发的实时检查场景，避免每次都弹一张多余的卡片；如果重新排序后的结果
    和上一批完全一样（没有变化），无论 push_empty 是什么都不会重复推送同一份内容。
    """
    fetch_result = fetch_all()

    today = date.today()
    today_str = today.isoformat()
    previous_news_rows = list(latest_batch_articles(kind="news", today=today_str))
    previous_paper_rows = list(latest_batch_articles(kind="paper", today=today_str))
    previous_news_ids = [r["id"] for r in previous_news_rows]
    previous_paper_ids = [r["id"] for r in previous_paper_rows]
    previous_news_id_set = set(previous_news_ids)
    previous_paper_id_set = set(previous_paper_ids)

    candidates = list(articles_fetched_on_local_day(today))
    news_candidates = [r for r in candidates if _category(r) == "news"]
    paper_candidates = [r for r in candidates if _category(r) == "paper"]

    news_candidates.sort(key=_prefilter_key, reverse=True)
    paper_candidates.sort(key=_prefilter_key, reverse=True)

    # 粗筛阶段保留目标条数 4 倍左右的候选，交给 LLM 在其中按重要性精选排序，
    # 既控制单次调用成本，又避免遗漏真正重要但来源权重较低的新闻。
    # 上一批的内容无条件保留进候选池（保证"依然重要的旧新闻"有机会被重新选中），
    # 新抓到的内容用来补满候选池剩余的名额。
    news_pool_size = max(settings.daily_top_n * 4, 30)
    paper_pool_size = max(settings.daily_paper_n * 4, 10)
    news_pool = previous_news_rows + [
        r for r in news_candidates if r["id"] not in previous_news_id_set
    ][: max(news_pool_size - len(previous_news_rows), 0)]
    paper_pool = previous_paper_rows + [
        r for r in paper_candidates if r["id"] not in previous_paper_id_set
    ][: max(paper_pool_size - len(previous_paper_rows), 0)]

    id_to_row = {r["id"]: r for r in candidates + previous_news_rows + previous_paper_rows}

    # 候选池是"最近两天内所有文章"（不再局限于没推送过的），每次都交给大模型重新按重要性排一遍，
    # 保证更新频率较低的源（比如英文站点）也始终有机会和最新的中文突发新闻放在一起重新竞争排名，
    # 不会因为"曾经被推送过"就永久出局。
    ranked_news = rank_and_summarize_news(news_pool, settings.daily_top_n) if news_pool else []
    news_rows = [
        _apply_summary(id_to_row[item["id"]], item["summary"], item.get("title_zh"))
        for item in ranked_news
        if item["id"] in id_to_row
    ]

    picked_papers = pick_papers(paper_pool, settings.daily_paper_n) if paper_pool else []
    paper_rows = [
        _apply_summary(id_to_row[item["id"]], item["summary"], item.get("title_zh"))
        for item in picked_papers
        if item["id"] in id_to_row
    ]

    new_news_ids = [r["id"] for r in news_rows]
    new_paper_ids = [r["id"] for r in paper_rows]
    has_any_content = bool(new_news_ids or new_paper_ids)
    content_changed = (new_news_ids != previous_news_ids) or (new_paper_ids != previous_paper_ids)
    newly_added_count = len(set(new_news_ids) - previous_news_id_set) + len(
        set(new_paper_ids) - previous_paper_id_set
    )

    push_succeeded = False
    should_push = push and ((has_any_content and content_changed) or (not has_any_content and push_empty))
    if should_push:
        try:
            if has_any_content:
                if newly_added_count > 0:
                    update_note = f"ℹ️ 本次有 {newly_added_count} 条新闻更新"
                else:
                    update_note = "ℹ️ 本次排序有微调，但都是此前已经看过的新闻"
                intro_titles = [r["title"] for r in news_rows] or [r["title"] for r in paper_rows]
                intro = generate_digest_intro(intro_titles)
                card = build_digest_card(today, intro, news_rows, paper_rows, update_note=update_note)
            else:
                intro = ""
                card = build_empty_digest_card(today)
            send_to_owner_card(card)
            push_succeeded = True
            if has_any_content:
                # 记录本次推送的标题/导读，问答功能（回答"今天的新闻是什么"）要用同一份标题+导读，
                # 保证定时推送和对话问答里看到的"新闻速览"完全一致。
                set_kv("last_digest_date", today.isoformat())
                set_kv("last_digest_intro", intro)
        except Exception:  # noqa: BLE001
            logger.exception("推送每日摘要失败，本次涉及的文章将保留待下次重试")

    # 只有真正推送成功且确实有变化，才更新"当前这一批"的标记；内容和上次完全一样就不用重复标记。
    if push_succeeded and has_any_content and content_changed:
        mark_digest(new_news_ids, new_paper_ids, today.isoformat())

    stats = {
        "fetched_new": fetch_result.inserted,
        "fetch_skipped": fetch_result.skipped,
        "news_candidates": len(news_candidates),
        "paper_candidates": len(paper_candidates),
        "content_changed": content_changed,
        "newly_added_count": newly_added_count,
        "news_pushed": len(news_rows) if push_succeeded and content_changed else 0,
        "papers_pushed": len(paper_rows) if push_succeeded and content_changed else 0,
        "push_attempted": push,
        "push_succeeded": push_succeeded,
        "digest_date": today.isoformat(),
    }
    logger.info("每日流水线执行完成: %s", stats)
    return stats
