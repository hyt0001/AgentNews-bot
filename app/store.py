"""SQLite 存储层：新闻库、对话历史、简单键值配置。"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import date as date_cls
from pathlib import Path
from typing import Iterator, Optional

from app.config import settings

_lock = threading.Lock()

def _utc_bounds_for_local_day(local_day: date_cls) -> tuple[str, str]:
    """
    把“本地日历天”转换为“UTC 时间范围”（naive ISO 字符串，直接用于 fetched_at 比较）。

    fetched_at 使用 datetime.utcnow().isoformat() 写入，因此这里也用 naive 的 UTC ISO 格式对齐。
    """
    now = datetime.now().astimezone()
    offset = now.utcoffset() or timedelta(0)

    start_local = datetime.combine(local_day, datetime.min.time())
    start_utc = start_local - offset
    end_utc = start_utc + timedelta(days=1)
    return start_utc.isoformat(), end_utc.isoformat()


def _connect() -> sqlite3.Connection:
    Path(settings.database_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.database_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                raw_summary TEXT,
                llm_summary TEXT,
                published_at TEXT,
                fetched_at TEXT NOT NULL,
                digest_date TEXT,
                pushed INTEGER NOT NULL DEFAULT 0,
                digest_rank INTEGER,
                digest_kind TEXT,
                title_zh TEXT,
                digest_batch_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_articles_digest_date ON articles(digest_date);
            CREATE INDEX IF NOT EXISTS idx_articles_fetched_at ON articles(fetched_at);

            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                open_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_history_open_id ON chat_history(open_id, id);

            CREATE TABLE IF NOT EXISTS kv_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        _migrate_articles_columns(conn)


def _migrate_articles_columns(conn: sqlite3.Connection) -> None:
    """给旧数据库补齐新增列（CREATE TABLE IF NOT EXISTS 不会给已存在的表加列）。"""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}
    if "digest_rank" not in existing:
        conn.execute("ALTER TABLE articles ADD COLUMN digest_rank INTEGER")
    if "digest_kind" not in existing:
        conn.execute("ALTER TABLE articles ADD COLUMN digest_kind TEXT")
    if "title_zh" not in existing:
        conn.execute("ALTER TABLE articles ADD COLUMN title_zh TEXT")
    if "digest_batch_at" not in existing:
        conn.execute("ALTER TABLE articles ADD COLUMN digest_batch_at TEXT")


# ---------- kv_config ----------

def get_kv(key: str) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM kv_config WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None


def set_kv(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO kv_config(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_owner_open_id() -> Optional[str]:
    return settings.owner_open_id or get_kv("owner_open_id")


def set_owner_open_id(open_id: str) -> None:
    set_kv("owner_open_id", open_id)


# ---------- articles ----------

@dataclass
class Article:
    url: str
    title: str
    source: str
    raw_summary: str
    published_at: Optional[str]


def article_exists(url: str) -> bool:
    with get_conn() as conn:
        row = conn.execute("SELECT 1 FROM articles WHERE url = ?", (url,)).fetchone()
        return row is not None


def recent_titles(days: int = 3) -> list[str]:
    """用于抓取阶段的标题级去重（跨天防止同一事件重复出现）。"""
    since = (datetime.utcnow() - timedelta(days=days)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT title FROM articles WHERE fetched_at >= ?", (since,)
        ).fetchall()
        return [r["title"] for r in rows]


def insert_article(article: Article) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO articles
                (url, title, source, raw_summary, published_at, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                article.url,
                article.title,
                article.source,
                article.raw_summary,
                article.published_at,
                datetime.utcnow().isoformat(),
            ),
        )
        return cur.lastrowid


def set_article_summary(article_id: int, summary: str, title_zh: str | None = None) -> None:
    with get_conn() as conn:
        if title_zh:
            conn.execute(
                "UPDATE articles SET llm_summary = ?, title_zh = ? WHERE id = ?",
                (summary, title_zh, article_id),
            )
        else:
            conn.execute(
                "UPDATE articles SET llm_summary = ? WHERE id = ?", (summary, article_id)
            )


def mark_digest(news_ids: list[int], paper_ids: list[int], digest_date: str) -> None:
    """把本次推送涉及的文章标记为"当前这一批"（digest_batch_at 打上同一个新时间戳），并记录它们在
    卡片里的编号/分组（news 或 paper，编号从 1 开始，和 cards.py 里渲染的顺序一一对应）。

    注意：这里允许重复调用同一批文章（比如某条老新闻这次依然最重要，被再次选中），
    每次调用都会覆盖 digest_rank/digest_batch_at，让它们始终代表"最新一批"，
    而不是不断在数据库里累加出越来越长的列表。
    """
    if not news_ids and not paper_ids:
        return
    batch_at = datetime.utcnow().isoformat()
    with get_conn() as conn:
        conn.executemany(
            "UPDATE articles SET digest_date = ?, pushed = 1, digest_rank = ?, digest_kind = 'news', "
            "digest_batch_at = ? WHERE id = ?",
            [(digest_date, rank, batch_at, aid) for rank, aid in enumerate(news_ids, start=1)],
        )
        conn.executemany(
            "UPDATE articles SET digest_date = ?, pushed = 1, digest_rank = ?, digest_kind = 'paper', "
            "digest_batch_at = ? WHERE id = ?",
            [(digest_date, rank, batch_at, aid) for rank, aid in enumerate(paper_ids, start=1)],
        )


def unpushed_articles(limit: int = 50) -> list[sqlite3.Row]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM articles WHERE pushed = 0 ORDER BY fetched_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return rows


def latest_batch_articles(kind: str | None = None, today: str | None = None) -> list[sqlite3.Row]:
    """返回"当前这一批"（最新一次 mark_digest 打上的 digest_batch_at）里的文章，
    用于重新排序时把上一批还值得保留的新闻也纳入候选池，允许它们被再次选中。

    传入 today（本地日期字符串，如"2026-07-29"）时，只有当最新这一批本身就属于 today 才会返回，
    否则说明最新一批是"昨天及更早"的，直接返回空——避免跨天时把前一天已经推送过的新闻
    继续当成"上一批"带进候选池，导致隔天新闻里还夹杂着昨天的旧内容。
    """
    with get_conn() as conn:
        latest = conn.execute(
            "SELECT digest_batch_at, digest_date FROM articles WHERE digest_batch_at IS NOT NULL "
            "ORDER BY digest_batch_at DESC LIMIT 1"
        ).fetchone()
        if not latest:
            return []
        if today is not None and latest["digest_date"] != today:
            return []
        if kind:
            rows = conn.execute(
                "SELECT * FROM articles WHERE digest_batch_at = ? AND digest_kind = ? ORDER BY digest_rank",
                (latest["digest_batch_at"], kind),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM articles WHERE digest_batch_at = ? ORDER BY digest_kind, digest_rank",
                (latest["digest_batch_at"],),
            ).fetchall()
        return rows


def latest_digest_articles() -> list[sqlite3.Row]:
    """返回最近一批（当前有效）推送内容，按卡片里的编号顺序（news 在前、paper 在后，各自从 1 开始）排列。
    只反映"当前这一批"（最多 daily_top_n 条），不会随着一天内反复询问而不断累加。"""
    return latest_batch_articles()


def articles_since(days: int) -> list[sqlite3.Row]:
    since = (datetime.utcnow() - timedelta(days=days)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM articles WHERE fetched_at >= ? ORDER BY fetched_at DESC",
            (since,),
        ).fetchall()
        return rows


def articles_fetched_on_local_day(local_day: date_cls) -> list[sqlite3.Row]:
    """
    返回指定“本地日历天”的文章候选。

    解决的问题：之前使用 rolling 24 小时窗口（UTC），会把“前一天傍晚抓到”的内容跨到次日早晨，
    造成你看到隔天仍夹杂前一天新闻。这里改为按本地日历天裁剪。
    """
    start_utc, end_utc = _utc_bounds_for_local_day(local_day)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM articles WHERE fetched_at >= ? AND fetched_at < ? ORDER BY fetched_at DESC",
            (start_utc, end_utc),
        ).fetchall()
        return rows


# ---------- chat_history ----------

def add_chat_message(open_id: str, role: str, content: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO chat_history(open_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (open_id, role, content, datetime.utcnow().isoformat()),
        )


def get_recent_chat(open_id: str, turns: int = 6) -> list[sqlite3.Row]:
    """返回最近 turns 轮（每轮含 user+assistant，约 2*turns 条记录），按时间正序。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_history WHERE open_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (open_id, turns * 2),
        ).fetchall()
        return list(reversed(rows))
