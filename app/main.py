"""程序入口：初始化数据库、启动定时任务与飞书长连接监听。"""
from __future__ import annotations

import argparse
import logging
import sys

from app.feishu.listener import run_forever
from app.pipeline import run_daily_digest
from app.scheduler import start_scheduler
from app.store import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("agentnews.main")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI新闻推送问答机器人")
    parser.add_argument(
        "--push-now",
        action="store_true",
        help="启动时立即执行一次抓取+摘要+推送，用于测试，不影响后续每日定时任务",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只抓取和生成摘要，不实际发送飞书消息（配合 --push-now 使用）",
    )
    parser.add_argument(
        "--no-listen",
        action="store_true",
        help="不启动长连接监听（仅用于单独跑一次流水线做测试）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    init_db()

    if args.push_now:
        logger.info("手动触发一次新闻流水线 (dry_run=%s) ...", args.dry_run)
        stats = run_daily_digest(push=not args.dry_run)
        logger.info("手动流水线结果: %s", stats)

    if args.no_listen:
        logger.info("已跳过长连接监听（--no-listen），程序退出。")
        return

    start_scheduler()

    try:
        run_forever()
    except KeyboardInterrupt:
        logger.info("收到退出信号，正在关闭...")
        sys.exit(0)


if __name__ == "__main__":
    main()
