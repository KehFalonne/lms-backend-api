from celery import shared_task

from apps.audit.services.retention_service import purge_audit_logs


@shared_task(ignore_result=True)
def purge_expired_audit_logs() -> int:
    """Daily beat job; no-op while AUDIT_RETENTION_DAYS is 0."""
    return purge_audit_logs()
