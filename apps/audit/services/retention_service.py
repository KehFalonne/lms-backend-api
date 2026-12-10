"""Retention policy for audit logs (database doc §22.1).

Records older than AUDIT_RETENTION_DAYS are purged; 0 (the default)
keeps everything. The append-only trigger only permits DELETE while the
transaction-local GUC app.audit_purge='on', so the purge is the single
controlled path around it.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.audit.services.audit_service import AuditService

logger = logging.getLogger(__name__)

PURGE_GUC = "app.audit_purge"


def purge_audit_logs(days=None) -> int:
    """Delete audit records older than `days`; None reads settings.

    Returns the number of records deleted (0 when retention is disabled).
    """
    if days is None:
        days = getattr(settings, "AUDIT_RETENTION_DAYS", 0)
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    if days <= 0:
        return 0

    cutoff = timezone.now() - timedelta(days=days)
    with transaction.atomic():
        # SET LOCAL is scoped to this transaction and connection, so the
        # trigger opens up for this delete and nothing else. It is reset
        # explicitly afterwards because a surrounding transaction (e.g.
        # ATOMIC_REQUESTS) would otherwise keep the bypass for its duration.
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL {PURGE_GUC} = 'on'")
        try:
            expired = AuditLog.objects.filter(created_at__lt=cutoff)
            count = expired.count()
            if count:
                expired.delete()
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL {PURGE_GUC} = 'off'")

    AuditService.record(
        action="AUDIT_LOG_PURGE",
        entity_type="AuditLog",
        metadata={
            "deleted": count,
            "retention_days": days,
            "cutoff": cutoff.isoformat(),
        },
    )
    if count:
        logger.info("Purged %s audit records older than %s days", count, days)
    return count
