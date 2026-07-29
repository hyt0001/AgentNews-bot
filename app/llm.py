"""封装对 DeepSeek（OpenAI 兼容接口）的调用。"""
from __future__ import annotations

from openai import OpenAI

from app.config import settings

_client: OpenAI | None = None


def get_client() -> OpenAI:
    global _client
    if _client is None:
        if not settings.deepseek_api_key:
            raise RuntimeError("缺少 DEEPSEEK_API_KEY，请先在 .env 中配置。")
        _client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
        )
    return _client


def chat(messages: list[dict], temperature: float = 0.3) -> str:
    client = get_client()
    response = client.chat.completions.create(
        model=settings.deepseek_model,
        messages=messages,
        temperature=temperature,
    )
    return response.choices[0].message.content or ""
