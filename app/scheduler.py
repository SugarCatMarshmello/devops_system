import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from .config import settings
from .services.assets import sync_all_assets
from .services.reports import send_weekly_report

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler()

def daily_job():
    logger.info("Running daily asset sync...")
    try:
        sync_all_assets()
        logger.info("Daily asset sync completed.")
    except Exception as e:
        logger.error(f"Daily asset sync failed: {e}")

def weekly_job():
    logger.info("Running weekly report job...")
    if not settings.weekly_report_enabled:
        logger.info("Weekly report is disabled, skipping.")
        return
    try:
        send_weekly_report(created_by="system")
        logger.info("Weekly report sent successfully.")
    except Exception as e:
        logger.error(f"Weekly report failed: {e}")

def setup_scheduler():
    scheduler.remove_all_jobs()
    
    try:
        daily_trigger = CronTrigger.from_crontab(settings.schedule_daily_cron, timezone=settings.timezone)
        scheduler.add_job(
            daily_job,
            trigger=daily_trigger,
            id='daily_asset_sync',
            replace_existing=True
        )
        logger.info(f"Set daily asset sync cron to: {settings.schedule_daily_cron}")
    except Exception as e:
        logger.error(f"Error setting up daily cron: {e}")
        
    try:
        weekly_trigger = CronTrigger.from_crontab(settings.schedule_weekly_cron, timezone=settings.timezone)
        scheduler.add_job(
            weekly_job,
            trigger=weekly_trigger,
            id='weekly_report',
            replace_existing=True
        )
        logger.info(f"Set weekly report cron to: {settings.schedule_weekly_cron}")
    except Exception as e:
        logger.error(f"Error setting up weekly cron: {e}")

def start_scheduler():
    setup_scheduler()
    if not scheduler.running:
        scheduler.start()
        logger.info("Background scheduler started.")
