from celery import shared_task

from . import services


@shared_task(ignore_result=True)
def poll_pending_payments() -> dict[str, int]:
    return services.poll_pending_payments()
