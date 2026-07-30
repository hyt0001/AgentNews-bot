"""每日定时任务调度（后台线程运行，不阻塞主线程的飞书长连接）。

用系统墙钟（datetime.now()）周期性判断是否到达推送时间，而不是依赖一次性的
长时间相对 sleep/wait。这样即使 Mac 进入 Deep Idle 把线程冻住，醒来后下一次
轮询读到的仍是真实墙钟时间，只要已经过了今日定时点且今天还没推送，就会立刻补跑。
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime

from app.config import settings
from app.pipeline import run_daily_digest
from app.store import get_kv

logger = logging.getLogger("agentnews.scheduler")

# 每隔多少秒读取一次系统时钟。30 秒足够：最坏只比设定时间晚约半分钟。
_POLL_INTERVAL_SECONDS = 30

_run_lock = threading.Lock()


def _parse_push_hm() -> tuple[int, int]:
    hour_str, minute_str = settings.daily_push_time.split(":")
    return int(hour_str), int(minute_str)


def _todays_scheduled_at(now: datetime) -> datetime:
    hour, minute = _parse_push_hm()
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _should_run_now(now: datetime | None = None) -> bool:
    """根据系统墙钟判断：已到/已过今日定时点，且今天还没有成功推送过。"""
    now = now or datetime.now()
    if now < _todays_scheduled_at(now):
        return False
    return get_kv("last_digest_date") != date.today().isoformat()


def _run_daily_job() -> None:
    # 防止轮询线程与手动触发偶发重叠
    if not _run_lock.acquire(blocking=False):
        logger.info("每日任务已在执行中，跳过本次触发")
        return
    try:
        run_daily_digest(push=True)
    except Exception:  # noqa: BLE001
        logger.exception("每日定时任务执行失败")
    finally:
        _run_lock.release()


def _wall_clock_loop(stop_event: threading.Event) -> None:
    hour, minute = _parse_push_hm()
    logger.info(
        "已启动墙钟调度：每天 %02d:%02d 推送；每 %d 秒读取一次系统时间判断是否到期",
        hour,
        minute,
        _POLL_INTERVAL_SECONDS,
    )
    while True:
        try:
            now = datetime.now()  # 系统墙钟，休眠醒来后会跳到真实当前时间
            if _should_run_now(now):
                logger.info(
                    "墙钟判定需要推送：now=%s，定时点=%s，last_digest_date=%s",
                    now.strftime("%Y-%m-%d %H:%M:%S"),
                    settings.daily_push_time,
                    get_kv("last_digest_date"),
                )
                _run_daily_job()
        except Exception:  # noqa: BLE001
            logger.exception("墙钟调度循环异常")

        if stop_event.wait(_POLL_INTERVAL_SECONDS):
            logger.info("墙钟调度循环已停止")
            break


def start_scheduler() -> threading.Event:
    """启动基于系统墙钟的后台调度循环，返回可用于停止的 Event。"""
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_wall_clock_loop,
        args=(stop_event,),
        name="digest-wall-clock",
        daemon=True,
    )
    thread.start()
    return stop_event
