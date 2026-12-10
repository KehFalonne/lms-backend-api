from celery import shared_task
from django.utils import timezone

from apps.assignments.models import Assignment
from apps.assignments.services.peer_review_service import (
    PEER_REVIEW_WINDOW,
    ensure_peer_reviews,
)
from apps.university.services.settings_service import PlatformSettings


@shared_task(ignore_result=True)
def assign_due_peer_reviews_task():
    if not PlatformSettings.is_enabled("feature.peer_review"):
        return

    now = timezone.now()
    assignments = Assignment.objects.filter(
        peer_review_enabled=True,
        due_at__lte=now,
        due_at__gte=now - PEER_REVIEW_WINDOW,
    ).iterator()
    for assignment in assignments:
        ensure_peer_reviews(assignment)
