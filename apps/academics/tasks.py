from celery import shared_task

from apps.academics.services.academic_period_service import (
    sync_current_academic_period,
)


@shared_task(ignore_result=True)
def sync_current_academic_period_task():
    return sync_current_academic_period()
