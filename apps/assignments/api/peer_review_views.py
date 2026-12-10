from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.assignments.models import Assignment, PeerReview
from apps.assignments.serializers import (
    PeerReviewFeedbackSerializer,
    PeerReviewLecturerSerializer,
    PeerReviewTaskSerializer,
)
from apps.assignments.services.peer_review_service import (
    ensure_peer_reviews,
    peer_review_deadline,
)
from apps.common.responses import error_response, success_response
from apps.courses.models import CourseEnrollment, EnrollmentStatus
from apps.courses.permissions import CanGradeCourse
from apps.university.services.settings_service import PlatformSettings


class AssignmentPeerReviewsView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request, pk):
        assignment = get_object_or_404(
            Assignment.objects.select_related("course_offering"), pk=pk
        )
        now = timezone.now()
        deadline = peer_review_deadline(assignment)
        can_grade = CanGradeCourse().has_object_permission(
            request, self, assignment.course_offering
        )

        enabled = (
            assignment.peer_review_enabled
            and PlatformSettings.is_enabled("feature.peer_review")
        )
        if can_grade:
            if enabled:
                ensure_peer_reviews(assignment)
            reviews = (
                PeerReview.objects.filter(assignment=assignment)
                .select_related("submission__student", "reviewer")
                .order_by("created_at")
            )
            return success_response(
                data={
                    "enabled": enabled,
                    "is_lecturer": True,
                    "is_open": assignment.due_at <= now <= deadline,
                    "is_closed": now > deadline,
                    "opens_at": assignment.due_at,
                    "due_at": deadline,
                    "reviews": PeerReviewLecturerSerializer(reviews, many=True).data,
                    "received_feedback": [],
                }
            )

        enrolled = CourseEnrollment.objects.filter(
            course_offering=assignment.course_offering,
            student=request.user,
            status=EnrollmentStatus.ACTIVE,
        ).exists()
        if not enrolled:
            return error_response("Not allowed.", status_code=403)
        if not enabled:
            return success_response(
                data={
                    "enabled": False,
                    "is_lecturer": False,
                    "is_open": assignment.due_at <= now <= deadline,
                    "is_closed": now > deadline,
                    "opens_at": assignment.due_at,
                    "due_at": deadline,
                    "reviews": [],
                    "received_feedback": [],
                }
            )

        ensure_peer_reviews(assignment)
        reviews = (
            PeerReview.objects.filter(assignment=assignment, reviewer=request.user)
            .select_related("submission")
            .order_by("created_at")
        )
        received_feedback = []
        if now >= deadline:
            received_feedback = list(
                PeerReview.objects.filter(
                    assignment=assignment,
                    submission__student=request.user,
                    submitted_at__isnull=False,
                )
                .order_by("submitted_at")
                .values("feedback", "submitted_at")
            )
        return success_response(
            data={
                "enabled": True,
                "is_lecturer": False,
                "is_open": assignment.due_at <= now <= deadline,
                "is_closed": now > deadline,
                "opens_at": assignment.due_at,
                "due_at": deadline,
                "reviews": PeerReviewTaskSerializer(reviews, many=True).data,
                "received_feedback": received_feedback,
            }
        )


class PeerReviewSubmitView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def post(self, request, pk):
        review = get_object_or_404(
            PeerReview.objects.select_related(
                "assignment", "assignment__course_offering", "submission"
            ),
            pk=pk,
            reviewer=request.user,
        )
        assignment = review.assignment
        now = timezone.now()
        enrolled = CourseEnrollment.objects.filter(
            course_offering=assignment.course_offering,
            student=request.user,
            status=EnrollmentStatus.ACTIVE,
        ).exists()
        if not enrolled:
            return error_response("Not allowed.", status_code=403)
        if (
            not assignment.peer_review_enabled
            or not PlatformSettings.is_enabled("feature.peer_review")
        ):
            return error_response("Peer review is disabled.", status_code=403)
        if review.submission.student_id == request.user.id:
            return error_response("You cannot review your own work.", status_code=403)
        if now < assignment.due_at:
            return error_response(
                "Peer reviews open after the assignment deadline.", status_code=400
            )
        if now > peer_review_deadline(assignment):
            return error_response("The peer-review deadline has passed.", status_code=400)

        serializer = PeerReviewFeedbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review.feedback = serializer.validated_data["feedback"]
        review.submitted_at = now
        review.save(update_fields=["feedback", "submitted_at", "updated_at"])
        return success_response(
            data=PeerReviewTaskSerializer(review).data,
            message="Peer feedback saved.",
            status=status.HTTP_200_OK,
        )
