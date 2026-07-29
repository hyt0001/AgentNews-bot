"""抓取 RSS 新闻源，做基础清洗、关键词过滤与去重，写入 SQLite。"""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from time import mktime

import feedparser
import httpx

from app.news.sources import AI_KEYWORDS, SOURCES
from app.store import Article, article_exists, insert_article, recent_titles

logger = logging.getLogger("agentnews.fetcher")

# 单次抓取每个源最多保留的条目数，避免个别源（尤其是 arXiv 这类合集）刷屏挤占其它新闻。
MAX_ENTRIES_PER_SOURCE = 20

_TAG_RE = re.compile(r"<[^>]+>")
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

# 短的英文缩写（ai/llm/gpt 等）用整词匹配，避免命中 "email"/"maintain" 这类误判；
# 中文关键词本身歧义低，直接用子串匹配即可。
_SHORT_LATIN_KEYWORDS = [k for k in AI_KEYWORDS if re.fullmatch(r"[a-z0-9]+", k) and len(k) <= 4]
_LONG_LATIN_KEYWORDS = [
    k for k in AI_KEYWORDS if re.fullmatch(r"[a-z0-9 .-]+", k) and k not in _SHORT_LATIN_KEYWORDS
]
_CJK_KEYWORDS = [k for k in AI_KEYWORDS if k not in _SHORT_LATIN_KEYWORDS and k not in _LONG_LATIN_KEYWORDS]
_SHORT_KEYWORD_RE = (
    re.compile(r"\b(" + "|".join(re.escape(k) for k in _SHORT_LATIN_KEYWORDS) + r")\b")
    if _SHORT_LATIN_KEYWORDS
    else None
)


def _clean_html(text: str) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _is_ai_related(title: str, summary: str) -> bool:
    haystack = f"{title} {summary}".lower()
    if _SHORT_KEYWORD_RE and _SHORT_KEYWORD_RE.search(haystack):
        return True
    if any(keyword in haystack for keyword in _LONG_LATIN_KEYWORDS):
        return True
    return any(keyword in haystack for keyword in _CJK_KEYWORDS)


def _fetch_via_curl(url: str) -> bytes:
    """部分站点（常见于国内一些 CDN/WAF）会针对 Python 的 TLS 客户端指纹拦截请求，
    但对系统自带的 curl 放行，这里作为最后一道兜底，通过子进程调用 curl 拉取原始内容。"""
    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", "15", "-L", "-A", _HEADERS["User-Agent"], url],
            capture_output=True,
            timeout=20,
            check=True,
        )
        return result.stdout
    except Exception as exc:  # noqa: BLE001
        logger.warning("curl 兜底拉取也失败(%s): %s", url, exc)
        return b""


def _fetch_feed(url: str):
    """依次尝试 httpx -> feedparser 直连 -> 系统 curl 子进程兜底，任意一种拿到条目即返回。"""
    try:
        resp = httpx.get(url, headers=_HEADERS, timeout=15, follow_redirects=True)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        if parsed.entries:
            return parsed
        logger.warning("httpx 拉取成功但未解析到条目(%s)，尝试其它方式", url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("httpx 拉取失败(%s)，尝试其它方式: %s", url, exc)

    try:
        parsed = feedparser.parse(url, request_headers=_HEADERS)
        if parsed.entries:
            return parsed
    except Exception as exc:  # noqa: BLE001
        logger.warning("feedparser 直连也失败(%s)，尝试 curl 兜底: %s", url, exc)

    content = _fetch_via_curl(url)
    return feedparser.parse(content) if content else feedparser.parse(b"")


def _entry_published_at(entry) -> str | None:
    for field in ("published_parsed", "updated_parsed"):
        value = getattr(entry, field, None)
        if value:
            return datetime.fromtimestamp(mktime(value), tz=timezone.utc).isoformat()
    return None


def _is_recent_enough(published_at: str | None, max_age_hours: int = 48) -> bool:
    if not published_at:
        return True  # 没有时间信息时不主动排除
    try:
        published = datetime.fromisoformat(published_at)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - published <= timedelta(hours=max_age_hours)


def _title_is_duplicate(title: str, seen_titles: list[str], threshold: float = 0.85) -> bool:
    for other in seen_titles:
        if SequenceMatcher(None, title, other).ratio() >= threshold:
            return True
    return False


@dataclass
class FetchResult:
    inserted: int
    skipped: int
    total_seen: int


def fetch_all(max_age_hours: int = 48) -> FetchResult:
    """抓取所有配置的 RSS 源，过滤+去重后写入数据库。"""
    seen_titles = recent_titles(days=3)
    inserted = 0
    skipped = 0
    total_seen = 0

    for source in SOURCES:
        try:
            parsed = _fetch_feed(source.url)
        except Exception:  # noqa: BLE001
            logger.exception("抓取源失败: %s", source.name)
            continue

        if getattr(parsed, "bozo", False) and not parsed.entries:
            logger.warning("解析源可能失败(%s): %s", source.name, getattr(parsed, "bozo_exception", ""))

        for entry in parsed.entries[:MAX_ENTRIES_PER_SOURCE]:
            total_seen += 1
            title = _clean_html(getattr(entry, "title", "")).strip()
            link = getattr(entry, "link", "").strip()
            raw_summary = _clean_html(getattr(entry, "summary", "") or getattr(entry, "description", ""))
            raw_summary = raw_summary[:800]

            if not title or not link:
                skipped += 1
                continue
            if article_exists(link):
                skipped += 1
                continue

            published_at = _entry_published_at(entry)
            if not _is_recent_enough(published_at, max_age_hours=max_age_hours):
                skipped += 1
                continue

            if source.keyword_filter and not _is_ai_related(title, raw_summary):
                skipped += 1
                continue

            if _title_is_duplicate(title, seen_titles):
                skipped += 1
                continue

            insert_article(
                Article(
                    url=link,
                    title=title,
                    source=source.name,
                    raw_summary=raw_summary,
                    published_at=published_at,
                )
            )
            seen_titles.append(title)
            inserted += 1

    logger.info("抓取完成：新增 %d 条，跳过 %d 条，共扫描 %d 条", inserted, skipped, total_seen)
    return FetchResult(inserted=inserted, skipped=skipped, total_seen=total_seen)


def source_names() -> list[str]:
    return [s.name for s in SOURCES]
