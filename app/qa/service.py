"""基于新闻库 + 多轮历史的问答服务。"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from app.config import settings
from app.llm import chat
from app.news.sources import SOURCES
from app.store import add_chat_message, articles_since, get_kv, get_recent_chat, latest_digest_articles

_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SOURCE_CATEGORY = {s.name: s.category for s in SOURCES}

# 用于识别"第N条/篇/个"这类明确的序号引用，命中后直接从数据库精确定位对应文章，
# 不再依赖大模型自己去数列表第几行——大模型容易被聊天历史里出现过的旧编号带偏。
_ORDINAL_RE = re.compile(r"第\s*([一二三四五六七八九十百千0-9]+)\s*([条篇个])")
_CN_DIGITS = {"零": 0, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_ordinal_to_int(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if "十" in raw:
        left, _, right = raw.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(raw) == 1:
        return _CN_DIGITS.get(raw)
    return None

SYSTEM_PROMPT = (
    "你是用户的私人AI新闻助手，负责基于「最近抓取的新闻资料」回答用户的问题。\n"
    "规则：\n"
    "1. 下面可能会提供「最近一次推送给用户的完整列表」，编号和用户在飞书卡片里看到的编号完全一致。"
    "如果该列表明确写着某天推送的新闻/论文条目，且用户问题里出现「第几条/篇/个」这类序号引用"
    "（比如「第二条」「第3篇论文」），必须严格对应到该列表里对应编号的条目；\n"
    "2. 【严禁编造】如果该列表是空的、缺失、或者只标注了日期没有具体条目，说明这批数据暂时没有"
    "记录编号信息，你必须如实告诉用户「暂时无法按编号查询，可以换成问具体话题/关键词试试」，"
    "绝对不能自己编造「新闻标题1」「论文标题1」这类占位符或虚构的列表去回答；\n"
    "3. 只有在下面的资料（推送列表或补充检索资料）里确实包含「论文/arXiv」来源的内容时，才能在回答中提及「论文」，"
    "如果资料里根本没有论文类条目，就完全不要在回答中提论文、不要生成「论文」板块；\n"
    "4. 其余问题优先依据提供的新闻资料作答，可以适当引用标题和链接，禁止编造资料中不存在的标题、链接或数据；\n"
    "5. 如果资料里确实没有能回答问题的内容，坦诚说明「最近的新闻里没有找到相关信息」，"
    "再基于你自己的知识简要补充（并说明这部分不是来自今日新闻）；\n"
    "6. 回答尽量简洁但信息完整，使用中文，适合在聊天软件里阅读；\n"
    "7. 如果用户是在追问之前的对话内容，可以结合对话历史理解「用户在问什么」，但绝不能把历史对话里"
    "出现过的旧新闻/旧日期/旧结论当作事实直接照搬到新回答里——每次回答「今天的新闻/日期」这类问题时，"
    "必须以本条系统消息里刚提供的最新资料为准；如果历史对话中的内容与最新资料矛盾（比如历史里说"
    "「今天全是论文」但最新资料明明有新闻），说明那是旧数据，直接忽略历史结论，只依据最新资料回答。\n"
    "8. 当用户要求列出多条新闻（比如「今天的新闻是什么」）时，必须先输出「最近一次推送给用户的完整列表」"
    "资料里给出的「标题」和「导读」两行（原样照抄，不要改写，标题类似「🗞️ 2026-07-28 AI 新闻速览」这样的格式），"
    "空一行后再列出各条新闻；如果资料里没有提供导读，就自己写一句不超过40字、概括这些新闻整体动态的导读。"
    "每条新闻严格按下面这个格式输出，条目之间空一行，不要用表格：\n"
    "   **N. [中文标题](链接)**\n"
    "   摘要：一段约100字的中文摘要（如果资料里的摘要不够长，可以基于资料内容适当扩写，但不能编造资料之外的信息）\n"
    "标题必须直接复用资料里给出的 [标题](链接) 形式原样输出（标题就是可点击的超链接），"
    "不要把链接拆成单独一行，也不要自己再翻译或改写标题——资料里提供的标题已经是中文"
    "（英文新闻的标题也已经预先翻译成中文了），直接使用即可。\n"
    "9. 回答一律使用标准 Markdown 语法（比如加粗用**双星号**、链接用[文字](网址)），消息会以支持 "
    "Markdown 渲染的卡片展示，不用担心格式符号显示不出来。"
)


def _tokenize(text: str) -> set[str]:
    text = (text or "").lower()
    tokens = set(_WORD_RE.findall(text))
    # 中文没有天然分词边界，退化为字符 bigram，粗略估计语义重叠
    cjk_chars = _CJK_RE.findall(text)
    for i in range(len(cjk_chars) - 1):
        tokens.add(cjk_chars[i] + cjk_chars[i + 1])
    return tokens


def _score(question_tokens: set[str], row: sqlite3.Row) -> int:
    haystack = f"{row['title']} {row['llm_summary'] or row['raw_summary'] or ''}"
    return len(question_tokens & _tokenize(haystack))


def retrieve_relevant(question: str, days: int | None = None, top_k: int = 6) -> list[sqlite3.Row]:
    days = days or settings.qa_recent_days
    rows = list(articles_since(days))
    # 问答场景默认只用"新闻"作为依据，不把论文类内容当作新闻回答给用户
    rows = [r for r in rows if _SOURCE_CATEGORY.get(r["source"], "news") == "news"]
    if not rows:
        return []

    question_tokens = _tokenize(question)
    scored = sorted(rows, key=lambda r: _score(question_tokens, r), reverse=True)

    top_matches = [r for r in scored if _score(question_tokens, r) > 0][:top_k]
    if top_matches:
        return top_matches
    # 没有明显关键词匹配时，退化为返回最近的几条，方便用户问"今天有什么新闻"这类泛化问题
    return rows[:top_k]


def _display_title(row: sqlite3.Row) -> str:
    try:
        return row["title_zh"] or row["title"]
    except (IndexError, KeyError):
        return row["title"]


def _format_context(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "（当前没有可用的新闻资料）"
    lines = []
    for row in rows:
        summary = row["llm_summary"] or (row["raw_summary"] or "")[:200]
        title = _display_title(row)
        lines.append(f"- [{title}]({row['url']})（来源：{row['source']}）\n  摘要：{summary}")
    return "\n".join(lines)


def _format_digest_context(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "（暂无最近推送记录，说明还没有成功推送过一次每日摘要）"
    news = [r for r in rows if r["digest_kind"] == "news"]
    papers = [r for r in rows if r["digest_kind"] == "paper"]
    if not news and not papers:
        return (
            f"（{rows[0]['digest_date']} 有推送记录，但这批数据是在编号功能上线前推送的，没有留下编号信息，"
            "无法按「第几条」回答，请改用具体新闻标题或关键词提问）"
        )
    digest_date = rows[0]["digest_date"]
    intro = get_kv("last_digest_intro") or ""
    lines = [f"标题：🗞️ {digest_date} AI 新闻速览"]
    if intro:
        lines.append(f"导读：{intro}")
    if news:
        lines.append("【新闻】")
        for r in news:
            summary = r["llm_summary"] or (r["raw_summary"] or "")[:200]
            title = _display_title(r)
            lines.append(f"{r['digest_rank']}. [{title}]({r['url']})（来源：{r['source']}）\n   摘要：{summary}")
    if papers:
        lines.append("【论文】")
        for r in papers:
            summary = r["llm_summary"] or (r["raw_summary"] or "")[:200]
            title = _display_title(r)
            lines.append(f"{r['digest_rank']}. [{title}]({r['url']})（来源：{r['source']}）\n   摘要：{summary}")
    return "\n".join(lines)


def _answer_ordinal(open_id: str, question: str, rank: int, kind_hint: str) -> str:
    """针对"第N条/篇"这类明确序号引用，直接从数据库精确取出那一条文章的资料喂给大模型，
    不掺杂"完整列表"或历史对话——这是根治"解释第几条却对不上"问题的关键：只要给大模型的资料里
    自始至终只有这一条文章，它就没有机会张冠李戴到历史对话里出现过的旧编号上。"""
    rows = latest_digest_articles()
    kinds_to_try = [kind_hint] + [k for k in ("news", "paper") if k != kind_hint]
    target = None
    for kind in kinds_to_try:
        target = next((r for r in rows if r["digest_kind"] == kind and r["digest_rank"] == rank), None)
        if target:
            break

    if not target:
        total_news = len([r for r in rows if r["digest_kind"] == "news"])
        if total_news:
            reply = f"抱歉，最近一批推送里只有 {total_news} 条新闻，没有第 {rank} 条，换个编号问问看？"
        else:
            reply = "抱歉，暂时没有可以按编号查询的推送记录，可以换成具体话题/关键词问我～"
        add_chat_message(open_id, "user", question)
        add_chat_message(open_id, "assistant", reply)
        return reply

    title = _display_title(target)
    summary = target["llm_summary"] or (target["raw_summary"] or "")[:300]
    system_prompt = (
        "你是用户的私人AI新闻助手。用户想让你详细介绍「最近一次推送」里明确某个编号对应的内容，"
        "下面给出的就是那一条的完整资料，请只依据这份资料展开介绍（可以合理扩写背景和意义，"
        "但不能编造资料之外的具体数字或事实）。不要参考、也不要提及任何历史对话里出现过的其它编号"
        "或列表——那些都是更早的、已经过期的推送内容，和用户这次问的编号无关。\n\n"
        f"标题：[{title}]({target['url']})\n来源：{target['source']}\n摘要：{summary}\n\n"
        "回答使用中文 Markdown（标题用**加粗**、保留可点击的链接），内容详细但不啰嗦。"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]
    reply = chat(messages, temperature=0.4)

    add_chat_message(open_id, "user", question)
    add_chat_message(open_id, "assistant", reply)
    return reply


def answer(open_id: str, question: str) -> str:
    ordinal_match = _ORDINAL_RE.search(question)
    if ordinal_match:
        rank = _cn_ordinal_to_int(ordinal_match.group(1))
        if rank:
            kind_hint = "paper" if ordinal_match.group(2) == "篇" else "news"
            return _answer_ordinal(open_id, question, rank, kind_hint)

    digest_text = _format_digest_context(latest_digest_articles())
    relevant = retrieve_relevant(question)
    context_text = _format_context(relevant)
    history_rows = get_recent_chat(open_id, turns=settings.qa_history_turns)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.append(
        {
            "role": "system",
            "content": (
                f"当前时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
                f"最近一次推送给用户的完整列表（回答「第几条/篇」时以此为准）：\n{digest_text}\n\n"
                f"补充检索到的相关资料（可能来自更早的新闻，仅供参考）：\n{context_text}"
            ),
        }
    )
    for row in history_rows:
        messages.append({"role": row["role"], "content": row["content"]})
    messages.append({"role": "user", "content": question})

    reply = chat(messages, temperature=0.4)

    add_chat_message(open_id, "user", question)
    add_chat_message(open_id, "assistant", reply)
    return reply
