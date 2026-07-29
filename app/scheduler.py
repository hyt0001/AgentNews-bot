"""每日定时任务调度（后台线程运行，不阻塞主线程的飞书长连接）。"""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.pipeline import run_daily_digest

logger = logging.getLogger("agentnews.scheduler")


def _run_daily_job() -> None:
    try:
        run_daily_digest(push=True)
    except Exception:  # noqa: BLE001
        logger.exception("每日定时任务执行失败")


def start_scheduler() -> BackgroundScheduler:
    hour_str, minute_str = settings.daily_push_time.split(":")
    trigger = CronTrigger(hour=int(hour_str), minute=int(minute_str))

    scheduler = BackgroundScheduler(timezone=None)
    scheduler.add_job(
        _run_daily_job,
        trigger,
        id="daily_news_digest",
        replace_existing=True,
        # APScheduler 默认只允许迟到 1 秒，超过就直接跳过整次执行（不会补跑）。
        # 飞书长连接偶发断线重连、系统短暂卡顿都可能让触发时间晚个几十秒到几分钟，
        # 放宽到 1 小时可以避免"网络抖动几十秒 = 今天完全不推送"这种情况。
        misfire_grace_time=3600,
    )
    scheduler.start()
    logger.info("已启动定时任务，每天 %s 自动推送新闻摘要", settings.daily_push_time)
    return scheduler
