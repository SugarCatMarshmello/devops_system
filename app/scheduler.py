from __future__ import annotations

import logging
from typing import Dict, List

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import settings
from .services.assets import sync_all_assets
from .services.reports import send_weekly_report
from .services.tencent_streams import (
    poll_tencent_events_fallback,
    poll_tencent_metrics,
    sync_tencent_bill_details_30m,
    sync_tencent_monthly_resource_summary,
    sync_tencent_orders_daily,
    sync_thewake_business_usage,
)

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler(
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 120,
    }
)


def daily_job() -> None:
    logger.info("Running daily asset sync...")
    try:
        sync_all_assets()
        logger.info("Daily asset sync completed.")
    except Exception as exc:  # noqa: BLE001
        logger.error("Daily asset sync failed: %s", exc)


def weekly_job() -> None:
    logger.info("Running weekly report job...")
    if not settings.weekly_report_enabled:
        logger.info("Weekly report is disabled, skipping.")
        return
    try:
        send_weekly_report(created_by="system")
        logger.info("Weekly report sent successfully.")
    except Exception as exc:  # noqa: BLE001
        logger.error("Weekly report failed: %s", exc)


def tencent_metrics_5m_job() -> None:
    """M2：每 5 分钟一轮性能指标轮询（周期开始后 30 秒内错峰下发）。"""
    poll_tencent_metrics(stagger_within_seconds=25.0, scheduled=True)


def tencent_events_fallback_5m_job() -> None:
    """M3 降级链路：当 ENABLE_EVENT_FALLBACK=true 时，每 5 分钟轮询实例状态差量合成生命周期事件。"""
    if not settings.enable_event_fallback:
        return
    poll_tencent_events_fallback(force=False, scheduled=True)


def tencent_billing_detail_30m_job() -> None:
    """M4.1：每 30 分钟拉取 L3 明细账单准实时对账。"""
    sync_tencent_bill_details_30m(scheduled=True)


def tencent_billing_monthly_job() -> None:
    """M4.2：每日 02:05 拉取月度资源汇总账单并执行退订->已退租流转。"""
    sync_tencent_monthly_resource_summary(scheduled=True)


def tencent_orders_daily_job() -> None:
    """M4.3：每日 02:15 拉取订单流水（水位 + 3 天回看滑窗容忍 T+1~T+2 延迟）。"""
    sync_tencent_orders_daily(scheduled=True)


def tencent_usage_daily_job() -> None:
    """流 4：每日 02:25 只读聚合自有平台 TheWake PostgreSQL usage_records 日调用量与 Token。"""
    sync_thewake_business_usage(scheduled=True)


def _register_cron_job(job_id: str, func, cron_expr: str, desc: str) -> None:
    try:
        trigger = CronTrigger.from_crontab(cron_expr, timezone=settings.timezone)
        scheduler.add_job(
            func,
            trigger=trigger,
            id=job_id,
            name=desc,
            replace_existing=True,
        )
        logger.info("Scheduled job [%s] (%s) -> cron='%s' tz='%s'", job_id, desc, cron_expr, settings.timezone)
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to schedule job [%s] (%s): %s", job_id, cron_expr, exc)


def setup_scheduler() -> None:
    scheduler.remove_all_jobs()

    # 原有全局每日资产同步与每周周报任务
    _register_cron_job("daily_asset_sync", daily_job, settings.schedule_daily_cron, "全局跨云资产日同步")
    _register_cron_job("weekly_report", weekly_job, settings.schedule_weekly_cron, "运维资产周报推送")

    # 腾讯云四流接入定时调度矩阵（M2 / M3 / M4 / 流4）
    _register_cron_job("tencent_metrics_5m", tencent_metrics_5m_job, "*/5 * * * *", "流2: 腾讯云5分钟性能指标错峰轮询")
    if settings.enable_event_fallback:
        _register_cron_job(
            "tencent_events_fallback_5m",
            tencent_events_fallback_5m_job,
            "*/5 * * * *",
            "流1: 腾讯云5分钟实例状态差量轮询(降级模式)",
        )
    _register_cron_job(
        "tencent_billing_detail_30m",
        tencent_billing_detail_30m_job,
        "*/30 * * * *",
        "流3: 费用中心30分钟L3明细对账",
    )
    _register_cron_job(
        "tencent_billing_monthly_daily",
        tencent_billing_monthly_job,
        "5 2 * * *",
        "流3: 费用中心每日月结与退租状态流转",
    )
    _register_cron_job(
        "tencent_orders_daily",
        tencent_orders_daily_job,
        "15 2 * * *",
        "流3: 订单流水每日同步(T+2三天滑窗)",
    )
    _register_cron_job(
        "tencent_usage_daily",
        tencent_usage_daily_job,
        "25 2 * * *",
        "流4: TheWake业务调用量只读日汇总",
    )


def list_scheduled_jobs() -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for job in scheduler.get_jobs():
        next_run = job.next_run_time.isoformat() if getattr(job, "next_run_time", None) else "--"
        items.append(
            {
                "id": str(job.id),
                "name": str(job.name or job.id),
                "trigger": str(job.trigger),
                "next_run_time": next_run,
            }
        )
    return items


def start_scheduler() -> None:
    setup_scheduler()
    if not scheduler.running:
        scheduler.start()
        logger.info("Background scheduler started with %d jobs.", len(scheduler.get_jobs()))
