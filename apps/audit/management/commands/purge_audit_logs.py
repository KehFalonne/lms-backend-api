from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.audit.services.retention_service import purge_audit_logs


class Command(BaseCommand):
    help = "Purge audit logs older than the retention window."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Retention window in days (default: AUDIT_RETENTION_DAYS).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many records would be purged without deleting.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        if days is None:
            days = getattr(settings, "AUDIT_RETENTION_DAYS", 0)
        if not days or days <= 0:
            self.stdout.write("Retention is disabled (0 days). Nothing to do.")
            return

        if options["dry_run"]:
            cutoff = timezone.now() - timedelta(days=days)
            count = AuditLog.objects.filter(created_at__lt=cutoff).count()
            self.stdout.write(
                f"Would purge {count} audit records older than {days} days "
                f"(cutoff {cutoff.isoformat()})."
            )
            return

        count = purge_audit_logs(days=days)
        self.stdout.write(
            self.style.SUCCESS(f"Purged {count} audit records older than {days} days.")
        )
