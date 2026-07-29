"""调用 LLM 对新闻候选池做重要性筛选排序，并生成中文摘要。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3

from app.llm import chat

logger = logging.getLogger("agentnews.summarizer")

_JSON_BLOCK_RE = re.compile(r"\{.*\}|\[.*\]", re.DOTALL)


def _extract_json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    match = _JSON_BLOCK_RE.search(text or "")
    if match:
        try:
            return json.loads(match.group(0))
        except (TypeError, ValueError):
            return None
    return None


def _parse_ranked_reply(raw_reply: str, pool_size: int) -> list[tuple[int, str, str]]:
    """把 LLM 返回的 JSON 解析成 [(原始index, summary, title_zh), ...]，保持返回顺序（即重要性顺序）。"""
    parsed = _extract_json(raw_reply)
    if not isinstance(parsed, list):
        return []
    results: list[tuple[int, str, str]] = []
    seen: set[int] = set()
    for item in parsed:
        try:
            idx = int(item["index"])
            summary = str(item["summary"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        title_zh = str(item.get("title_zh") or "").strip()
        if 0 <= idx < pool_size and idx not in seen and summary:
            seen.add(idx)
            results.append((idx, summary, title_zh))
    return results


def _fallback_pick(rows: list[sqlite3.Row], top_n: int) -> list[dict]:
    """LLM 调用失败或返回格式异常时的兜底：直接取候选池前 top_n 条，不生成摘要（展示时会退化用原始摘要）。"""
    return [{"id": r["id"], "summary": None, "title_zh": None} for r in rows[:top_n]]


NEWS_SYSTEM_PROMPT = (
    "你是一名资深AI行业新闻编辑，需要从候选新闻里挑选出对AI行业最重要、最值得关注的条目，"
    "并按重要性从高到低排序。判断重要性时优先考虑：头部公司/机构的重大发布（新模型、新产品、新政策）、"
    "重大融资/收购、行业里程碑事件、有广泛社会影响的事件；"
    "避免选择内容重复、纯营销通稿、小道消息或影响力很小的条目。\n"
    "候选新闻里既有中文（国内）来源也有英文（国际）来源，读者希望看到中英文资讯的均衡呈现，"
    "不要因为中文来源更新更频繁、时间戳更新，就系统性地把英文/国际新闻排到很靠后甚至完全选不进最终结果——"
    "只要英文新闻本身的重要性能排进前列，就应该正常入选；如果候选池里中英文都有分量相当的重要新闻，"
    "最终结果应尽量兼顾两者，不要让某一种语言的来源完全主导榜单。"
)

PAPER_SYSTEM_PROMPT = (
    "你是AI领域的研究员，需要从候选论文摘要中挑选出最值得非专业读者关注的几篇"
    "（优先选择有实际影响力、方法新颖或结果亮眼的工作，避免过于狭窄冷门的方向），"
    "并用通俗易懂的中文概括其核心贡献。"
)


def rank_and_summarize_news(rows: list[sqlite3.Row], top_n: int) -> list[dict]:
    """从新闻候选池中按重要性精选排序，返回 [{"id":..., "summary":...}]，顺序即重要性顺序（第一条最重要）。"""
    if not rows or top_n <= 0:
        return []

    items = [
        {"index": idx, "title": r["title"], "source": r["source"], "excerpt": (r["raw_summary"] or "")[:300]}
        for idx, r in enumerate(rows)
    ]
    user_prompt = (
        f"请从下面 {len(rows)} 条候选新闻中选出最多 {top_n} 条最重要的，按重要性从高到低排序。"
        '为每条生成一句40-70字的中文摘要（说明"谁做了什么、有何影响"，不要照抄原标题，不要编造原文没有的信息）。'
        "同时给出中文标题 title_zh：如果原标题已经是中文，就原样返回；如果原标题是英文或其他语言，"
        "翻译成简洁准确、符合中文新闻标题习惯的中文标题（不是逐字直译，可适当意译）。"
        '严格按 JSON 数组返回，每个元素形如 {"index": 原始序号, "title_zh": "...", "summary": "..."}，'
        "不要输出多余文字，数组的先后顺序就代表重要性排序（第一个元素最重要）。\n\n"
        f"候选新闻列表：\n{json.dumps(items, ensure_ascii=False, indent=2)}"
    )

    try:
        raw_reply = chat(
            [
                {"role": "system", "content": NEWS_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
        )
    except Exception:  # noqa: BLE001
        logger.exception("调用LLM筛选排序新闻失败，退化为候选池前N条（未按重要性排序）")
        return _fallback_pick(rows, top_n)

    ranked = _parse_ranked_reply(raw_reply, len(rows))
    if not ranked:
        logger.warning("LLM新闻排序返回格式异常，退化处理: %s", raw_reply[:200])
        return _fallback_pick(rows, top_n)

    return [
        {"id": rows[idx]["id"], "summary": summary, "title_zh": title_zh or None}
        for idx, summary, title_zh in ranked[:top_n]
    ]


def pick_papers(rows: list[sqlite3.Row], top_n: int) -> list[dict]:
    """从论文候选池中挑选最值得关注的几篇，返回 [{"id":..., "summary":...}]。"""
    if not rows or top_n <= 0:
        return []

    items = [
        {"index": idx, "title": r["title"], "excerpt": (r["raw_summary"] or "")[:400]}
        for idx, r in enumerate(rows)
    ]
    user_prompt = (
        f"请从下面 {len(rows)} 篇候选论文中选出最多 {top_n} 篇最值得关注的。"
        "为每篇生成一句50-80字的中文摘要（说明研究问题和核心贡献，避免堆砌术语）。"
        "同时给出中文标题 title_zh：把原标题（通常是英文）翻译/意译成简洁易懂的中文标题。"
        '严格按 JSON 数组返回，每个元素形如 {"index": 原始序号, "title_zh": "...", "summary": "..."}，'
        "不要输出多余文字。\n\n"
        f"候选论文列表：\n{json.dumps(items, ensure_ascii=False, indent=2)}"
    )

    try:
        raw_reply = chat(
            [
                {"role": "system", "content": PAPER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,
        )
    except Exception:  # noqa: BLE001
        logger.exception("调用LLM挑选论文失败，退化为候选池前N篇")
        return _fallback_pick(rows, top_n)

    picked = _parse_ranked_reply(raw_reply, len(rows))
    if not picked:
        logger.warning("LLM论文挑选返回格式异常，退化处理: %s", raw_reply[:200])
        return _fallback_pick(rows, top_n)

    return [
        {"id": rows[idx]["id"], "summary": summary, "title_zh": title_zh or None}
        for idx, summary, title_zh in picked[:top_n]
    ]


def generate_digest_intro(top_titles: list[str]) -> str:
    """基于当日标题生成一句简短导读，用于卡片头部。失败时返回默认文案。"""
    if not top_titles:
        return "今天暂时没有抓到新的AI资讯，休息一下也不错～"
    try:
        reply = chat(
            [
                {
                    "role": "system",
                    "content": "你是AI新闻编辑，请用一句话（不超过40字）概括今天AI圈的整体动态，语气自然，不要用感叹号堆砌。",
                },
                {
                    "role": "user",
                    "content": "今日新闻标题：\n" + "\n".join(f"- {t}" for t in top_titles),
                },
            ],
            temperature=0.5,
        )
        return reply.strip() or "今日AI要闻已整理好，一起来看看～"
    except Exception:  # noqa: BLE001
        logger.exception("生成导读失败，使用默认文案")
        return "今日AI要闻已整理好，一起来看看～"
