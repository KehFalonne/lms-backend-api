from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count

from apps.university.models import PlatformSetting


class Command(BaseCommand):
    help = (
        "Report and remove duplicate PlatformSetting rows, keeping the most "
        "recently updated row per key. Dry-run by default; pass --apply to delete."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Delete duplicate rows (default: report only).",
        )

    def handle(self, *args, **options):
        duplicates = (
            PlatformSetting.objects.values("key")
            .annotate(row_count=Count("id"))
            .filter(row_count__gt=1)
            .order_by("key")
        )

        if not duplicates.exists():
            self.stdout.write("No duplicate platform settings found.")
            return

        removed = 0
        with transaction.atomic():
            for row in duplicates:
                key = row["key"]
                rows = list(
                    PlatformSetting.objects.filter(key=key).order_by(
                        "-updated_at", "-id"
                    )
                )
                keep, extras = rows[0], rows[1:]
                self.stdout.write(
                    f"{key}: keeping id={keep.pk}, removing {len(extras)} duplicate(s)"
                )
                if options["apply"]:
                    PlatformSetting.objects.filter(
                        pk__in=[record.pk for record in extras]
                    ).delete()
                    removed += len(extras)

        if options["apply"]:
            self.stdout.write(
                self.style.SUCCESS(f"Removed {removed} duplicate platform setting row(s).")
            )
            self.stdout.write(
                "Confirm the unique key constraint is in place with "
                "`manage.py showmigrations university` and `manage.py migrate`."
            )
        else:
            self.stdout.write("Dry run: re-run with --apply to delete these rows.")