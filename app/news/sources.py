"""RSS 新闻源配置。可按需增删。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    category: str = "news"  # "news"：时事资讯，参与每日新闻榜单；"paper"：学术论文，单独成栏，不与新闻抢名额
    weight: int = 1  # 粗筛阶段的初步权重（数字越大越优先进入候选池），最终排序由 LLM 按重要性决定
    keyword_filter: bool = False  # True 表示该源覆盖面较广（非纯AI媒体），需要用 AI_KEYWORDS 过滤非AI内容


SOURCES: list[Source] = [
    # ---- 中文 AI/科技资讯 ----
    Source("量子位", "https://www.qbitai.com/feed", weight=3),
    Source("36氪", "https://36kr.com/feed", weight=2, keyword_filter=True),
    Source("InfoQ中文", "https://www.infoq.cn/feed", weight=1, keyword_filter=True),
    Source("雷锋网", "https://www.leiphone.com/feed", weight=2, keyword_filter=True),
    Source("钛媒体", "http://www.tmtpost.com/feed", weight=2, keyword_filter=True),
    # 说明：机器之心官方 RSS（jiqizhixin.com/rss）目前会被其反爬网关拦截，
    # 无论是普通请求还是带浏览器 UA / curl 都会跳转到验证页拿不到真实内容，故暂不收录。
    # 实测过的其它候选（澎湃新闻、财新网、新浪科技、网易科技、虎嗅、极客公园）目前公开RSS
    # 均已失效（404/502/无法解析），如果之后找到可用的镜像源可以再加回来。

    # ---- 英文 AI 资讯 ----
    Source("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/", weight=3),
    Source("VentureBeat AI", "https://venturebeat.com/category/ai/feed/", weight=3),
    Source("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", weight=2),
    Source(
        "MIT Technology Review AI",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        weight=2,
    ),
    # 综合性大报，覆盖面广，需要 AI 关键词过滤（Reuters 官方 RSS 已在近年停用，实测所有已知
    # 地址均返回 404，暂不收录，如果之后找到可用的替代镜像源可以再加回来）。
    Source(
        "NYT Technology",
        "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml",
        weight=3,
        keyword_filter=True,
    ),

    # ---- 官方一手信源（大厂技术博客，权威性高，属于新闻而非论文） ----
    Source("OpenAI Blog", "https://openai.com/news/rss.xml", weight=3),
    Source("Google AI Blog", "https://blog.google/technology/ai/rss/", weight=3, keyword_filter=True),
    Source("DeepMind Blog", "https://deepmind.google/blog/feed/basic/", weight=3),

    # ---- 社区 ----
    Source("Hacker News (Front Page)", "https://hnrss.org/frontpage", weight=1, keyword_filter=True),

    # ---- 论文（单独成栏，不与新闻抢每日名额） ----
    Source("arXiv cs.AI", "https://rss.arxiv.org/rss/cs.AI", category="paper", weight=1),
]

# 用于从综合类信息源（如 36氪/InfoQ/Hacker News）里粗略过滤出 AI 相关内容
AI_KEYWORDS = [
    "ai", "artificial intelligence", "llm", "gpt", "large language model",
    "machine learning", "openai", "anthropic", "claude", "gemini", "deepseek",
    "人工智能", "大模型", "机器学习", "神经网络", "生成式", "智能体", "agent",
]
