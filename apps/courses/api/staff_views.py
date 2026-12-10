from django.shortcuts import get_object_or_404
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.common.responses import error_response, success_response
from apps.courses.models import (
    CourseEnrollment,
    CourseOffering,
    EnrollmentStatus,
)
from apps.courses.serializers import StaffEnrollmentRecordSerializer
from apps.grading.models import Grade
from apps.grading.services.grade_service import GradeService


def _require_permission(request, *codes):
    return request.user.has_global_permission_code(*codes)


class StaffPendingEnrollmentsView(APIView):
    """GET /api/v1/staff/pending-enrollments/ — institution-wide pending requests."""

    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request):
        if not _require_permission(request, "enrollments.manage"):
            return error_response(
                "Only staff can view pending enrollment requests.",
                status_code=403,
            )
        qs = (
            CourseEnrollment.objects.filter(status=EnrollmentStatus.PENDING)
            .select_related(
                "student",
                "course_offering",
                "course_offering__course",
                "course_offering__semester",
                "course_offering__programme",
            )
            .order_by("enrolled_at")
        )
        return success_response(data=StaffEnrollmentRecordSerializer(qs, many=True).data)


class StudentEnrollmentHistoryView(APIView):
    """GET /api/v1/students/<uuid:student_id>/enrollments/ — staff-facing history."""

    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request, student_id):
        if not _require_permission(request, "users.view"):
            return error_response(
                "Only staff can view student enrollment history.",
                status_code=403,
            )
        student = get_object_or_404(User, pk=student_id)
        qs = (
            student.enrollments.select_related(
                "course_offering",
                "course_offering__course",
                "course_offering__semester",
                "course_offering__programme",
            )
            .order_by("-enrolled_at")
        )
        return success_response(data=StaffEnrollmentRecordSerializer(qs, many=True).data)


class StudentGradesSummaryView(APIView):
    """GET /api/v1/students/<uuid:student_id>/grades/summary/ — per-course results."""

    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request, student_id):
        if not _require_permission(request, "users.view"):
            return error_response(
                "Only staff can view student grades.",
                status_code=403,
            )
        student = get_object_or_404(User, pk=student_id)
        offering_ids = (
            Grade.objects.filter(student=student)
            .values_list("grade_item__course_offering_id", flat=True)
            .distinct()
        )
        offerings = CourseOffering.objects.filter(pk__in=list(offering_ids)).select_related(
            "course", "semester"
        ).order_by("-semester__start_date", "course__code")
        rows = []
        for offering in offerings:
            final = GradeService.compute_final_grade(
                course_offering_id=offering.id, student=student
            )
            rows.append(
                {
                    "courseOfferingId": str(offering.id),
                    "courseCode": offering.course.code,
                    "courseTitle": offering.course.title,
                    "semester": offering.semester.name,
                    "section": offering.section,
                    "percentage": str(final["percentage"]),
                    "letterGrade": final["letterGrade"],
                }
            )
        return success_response(data=rows)
