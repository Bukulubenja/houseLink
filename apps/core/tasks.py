from celery import shared_task

from . import backups
from .sms import SmsError, send_sms


@shared_task(
    autoretry_for=(SmsError,),
    retry_backoff=True,
    retry_backoff_max=60,
    max_retries=4,
    ignore_result=True,
)
def send_sms_task(to: str, body: str) -> None:
    send_sms(to, body)


@shared_task(ignore_result=True, time_limit=40 * 60, soft_time_limit=35 * 60)
def backup_database() -> str:
    """Nightly. Skips quietly (with a warning) where no bucket is configured, e.g. dev."""
    if not backups.is_configured():
        backups.logger.warning("Skipping database backup: no backup bucket configured")
        return "skipped"
    return backups.run_backup().key
