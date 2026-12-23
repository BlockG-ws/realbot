from zoneinfo import ZoneInfo

from adapters.db.stats import reset_daily_message_stats
from adapters.scheduler.core import Scheduler


async def reset_daily_stats() -> None:
    """每天零点清空当天的消息统计，供次日重新累计。"""
    await reset_daily_message_stats()


def schedule_daily_stats_reset() -> None:
    """注册每天零点的统计清理任务。"""
    Scheduler.scheduler.add_job(
        reset_daily_stats,
        trigger="cron",
        hour=0,
        minute=0,
        timezone=ZoneInfo("Asia/Shanghai"),
        id="stats_daily_reset",
        replace_existing=True,
    )
