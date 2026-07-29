"""集中管理环境变量与运行时配置。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _get_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value else default


@dataclass(frozen=True)
class Settings:
    feishu_app_id: str = os.getenv("FEISHU_APP_ID", "")
    feishu_app_secret: str = os.getenv("FEISHU_APP_SECRET", "")
    owner_open_id: str = os.getenv("OWNER_OPEN_ID", "")

    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    daily_push_time: str = os.getenv("DAILY_PUSH_TIME", "08:00")
    daily_top_n: int = _get_int("DAILY_TOP_N", 10)
    # 默认不推送论文，只推送实时新闻；如果想额外看几篇论文摘要，在 .env 里把它调大于 0 即可
    daily_paper_n: int = _get_int("DAILY_PAPER_N", 0)
    qa_recent_days: int = _get_int("QA_RECENT_DAYS", 3)
    qa_history_turns: int = _get_int("QA_HISTORY_TURNS", 6)

    database_path: str = os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "agentnews.db"))

    def validate_for_listener(self) -> None:
        missing = [
            name
            for name, value in (
                ("FEISHU_APP_ID", self.feishu_app_id),
                ("FEISHU_APP_SECRET", self.feishu_app_secret),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                f"缺少必要的环境变量: {', '.join(missing)}。请先复制 .env.example 为 .env 并填写。"
            )


settings = Settings()
