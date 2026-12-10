from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.assignments.models import (
    Assignment,
    AssignmentSubmission,
    PeerReview,
    SubmissionStatus,
)
from apps.university.services.settings_service import PlatformSettings

PEER_REVIEW_WINDOW = timedelta(days=7)
REVIEWS_PER_STUDENT = 2


def peer_review_deadline(assignment: Assignment):
    return assignment.due_at + PEER_REVIEW_WINDOW


@transaction.atomic
def ensure_peer_reviews(assignment: Assignment) -> None:
    if (
        not PlatformSettings.is_enabled("feature.peer_review")
        or not assignment.peer_review_enabled
        or assignment.due_at is None
    ):
        return

    now = timezone.now()
    if now < assignment.due_at or now > peer_review_deadline(assignment):
        return
    if PeerReview.objects.filter(assignment=assignment).exists():
        return

    eligible = (
        AssignmentSubmission.objects.filter(
            assignment=assignment,
            submitted_at__lte=assignment.due_at,
            status__in=[
                SubmissionStatus.SUBMITTED,
                SubmissionStatus.LATE,
                SubmissionStatus.GRADED,
                SubmissionStatus.RETURNED,
            ],
        )
        .order_by("student_id", "-submitted_at", "-attempt_number")
        .select_related("student")
    )
    latest_by_student = {}
    for submission in eligible:
        latest_by_student.setdefault(submission.student_id, submission)

    submissions = list(latest_by_student.values())
    if len(submissions) < 2:
        return

    review_count = min(REVIEWS_PER_STUDENT, len(submissions) - 1)
    reviews = []
    for reviewer_index, reviewer_submission in enumerate(submissions):
        for offset in range(1, review_count + 1):
            target = submissions[(reviewer_index + offset) % len(submissions)]
            reviews.append(
                PeerReview(
                    assignment=assignment,
                    submission=target,
                    reviewer_id=reviewer_submission.student_id,
                )
            )
    PeerReview.objects.bulk_create(reviews, ignore_conflicts=True)
