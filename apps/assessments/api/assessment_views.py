from uuid import UUID

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.assessments.models import (
    Assessment,
    AssessmentQuestion,
    AssessmentStatus,
    Question,
)
from apps.assessments.serializers import (
    AssessmentDetailStudentSerializer,
    AssessmentListSerializer,
    AssessmentQuestionSerializer,
    AssessmentQuestionStudentSerializer,
    AssessmentSerializer,
)
from apps.common.responses import error_response, success_response
from apps.courses.models import CourseOffering
from apps.courses.permissions import CanManageCourseContent


def _is_administrator(user):
    return user.is_superuser or user.has_global_role(
        "SUPER_ADMIN", "UNIVERSITY_ADMIN"
    )


def _can_manage(request, offering, view) -> bool:
    return CanManageCourseContent().has_object_permission(request, view, offering)


def _is_ca_assessment(a) -> bool:
    """True when any CA-exam workflow feature is configured on the assessment."""
    return bool(
        a.is_code_gated
        or a.ca_invigilator_id
        or a.ca_opens_at
        or a.ca_last_entry_at
        or a.serve_question_count
        or a.randomize_question_order
        or a.proctoring_enabled
        or a.proctoring_max_violations
        or a.proctoring_mode != "LOGGING"
        or a.proctoring_enforcement != "REVIEW_ONLY"
    )


def _can_publish(request, assessment, view) -> bool:
    if _is_ca_assessment(assessment) and not _is_administrator(request.user):
        return False
    if _is_administrator(request.user):
        return True
    if assessment.created_by_id != request.user.id:
        return False
    return CanManageCourseContent().has_object_permission(
        request, view, assessment.course_offering
    )


CA_CONFIG_FIELDS = {
    "ca_opens_at",
    "ca_last_entry_at",
    "serve_question_count",
    "randomize_question_order",
    "proctoring_enabled",
    "proctoring_max_violations",
    "proctoring_mode",
    "proctoring_enforcement",
}


def _reject_ca_fields_for(user, validated_data) -> bool:
    if _is_administrator(user):
        return False
    return CA_CONFIG_FIELDS & set(validated_data)


class OfferingAssessmentListCreateView(APIView):
    """GET/POST /api/v1/course-offerings/{offering_id}/assessments/"""

    serializer_class = AssessmentSerializer
    permission_classes = [IsAuthenticatedAndActive]
    course_permission_codes_by_method = {
        "GET": [
            "assessments.create",
            "assessments.update",
            "assessments.delete",
            "assessments.publish",
        ],
        "POST": ["assessments.create"],
    }

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticatedAndActive(), CanManageCourseContent()]
        return super().get_permissions()

    def get(self, request, offering_id):
        offering = get_object_or_404(CourseOffering, pk=offering_id)
        qs = offering.assessments.all()
        if not _can_manage(request, offering, self):
            qs = qs.filter(status=AssessmentStatus.PUBLISHED)
        return success_response(data=AssessmentListSerializer(qs, many=True).data)

    def post(self, request, offering_id):
        offering = get_object_or_404(CourseOffering, pk=offering_id)
        self.check_object_permissions(request, offering)

        serializer = AssessmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if "ca_invigilator" in serializer.validated_data and not _is_administrator(
            request.user
        ):
            return error_response(
                "Only administrators may assign CA invigilators.", status_code=403
            )
        if _reject_ca_fields_for(request.user, serializer.validated_data):
            return error_response(
                "Only administrators and staff may configure CA exam settings.",
                status_code=403,
            )
        serializer.validated_data.pop("course_offering_id", None)

        assessment = Assessment.objects.create(
            course_offering=offering,
            created_by=request.user,
            **serializer.validated_data,
        )
        return success_response(
            data=AssessmentSerializer(assessment).data,
            message="Assessment created.",
            status=status.HTTP_201_CREATED,
        )


class AssessmentDetailView(APIView):
    """GET/PATCH/DELETE /api/v1/assessments/{id}/"""

    serializer_class = AssessmentSerializer
    permission_classes = [IsAuthenticatedAndActive]
    course_permission_codes_by_method = {
        "GET": [
            "assessments.create",
            "assessments.update",
            "assessments.delete",
            "assessments.publish",
        ],
        "PATCH": ["assessments.update"],
        "PUT": ["assessments.update"],
        "DELETE": ["assessments.delete"],
    }

    def get_permissions(self):
        if self.request.method in ("PATCH", "PUT", "DELETE"):
            return [IsAuthenticatedAndActive(), CanManageCourseContent()]
        return super().get_permissions()

    def _get(self, pk):
        return get_object_or_404(Assessment, pk=pk)

    def get(self, request, pk):
        a = self._get(pk)
        if (
            a.status != AssessmentStatus.PUBLISHED
            and not _can_manage(request, a.course_offering, self)
        ):
            return error_response("Assessment not found.", status_code=404)
        if not _can_manage(request, a.course_offering, self):
            return success_response(
                data=AssessmentDetailStudentSerializer(
                    a, context={"request": request}
                ).data
            )
        return success_response(data=AssessmentSerializer(a).data)

    def patch(self, request, pk):
        a = self._get(pk)
        self.check_object_permissions(request, a.course_offering)
        serializer = AssessmentSerializer(a, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        if "ca_invigilator" in serializer.validated_data and not _is_administrator(
            request.user
        ):
            return error_response(
                "Only administrators may assign CA invigilators.", status_code=403
            )
        if _reject_ca_fields_for(request.user, serializer.validated_data):
            return error_response(
                "Only administrators and staff may configure CA exam settings.",
                status_code=403,
            )
        serializer.validated_data.pop("course_offering_id", None)
        serializer.save()
        return success_response(data=AssessmentSerializer(a).data)

    def delete(self, request, pk):
        a = self._get(pk)
        self.check_object_permissions(request, a.course_offering)
        a.delete()
        return success_response(message="Assessment deleted.")


class AssessmentPublishView(APIView):
    """POST /api/v1/assessments/{id}/publish/ — admins, staff, or the creator."""

    serializer_class = AssessmentSerializer
    permission_classes = [IsAuthenticatedAndActive, CanManageCourseContent]
    required_course_permissions = ["assessments.publish"]

    def post(self, request, pk):
        a = get_object_or_404(Assessment, pk=pk)
        if not _can_publish(request, a, self):
            return error_response(
                "You cannot publish this assessment.",
                status_code=403,
            )
        self.check_object_permissions(request, a.course_offering)
        if not a.assessment_questions.exists():
            return error_response(
                "Cannot publish an assessment with no questions.", status_code=400
            )
        a.publish()

        from apps.notifications.services.notification_service import (
            NotificationService,
        )

        try:
            detail = ""
            if a.available_until:
                detail = f" · Opens {a.available_from.strftime('%b %d') if a.available_from else 'now'} until {a.available_until.strftime('%b %d, %Y')}"
            NotificationService.notify_enrolled_students(
                course_offering_id=a.course_offering_id,
                type="ASSESSMENT",
                title=f"New assessment: {a.title}",
                message=f"{a.assessment_type.replace('_', ' ').title()}{detail}",
                entity_type="assessment",
                entity_id=a.id,
                data={
                    "assessmentId": str(a.id),
                    "courseOfferingId": str(a.course_offering_id),
                },
            )
        except Exception:
            pass

        return success_response(
            data=AssessmentSerializer(a).data,
            message="Assessment published.",
        )


class AssessmentCloseView(APIView):
    """POST /api/v1/assessments/{id}/close/"""

    serializer_class = AssessmentSerializer
    permission_classes = [IsAuthenticatedAndActive, CanManageCourseContent]
    required_course_permissions = ["assessments.update"]

    def post(self, request, pk):
        a = get_object_or_404(Assessment, pk=pk)
        self.check_object_permissions(request, a.course_offering)
        a.status = AssessmentStatus.CLOSED
        a.save(update_fields=["status", "updated_at"])
        return success_response(data=AssessmentSerializer(a).data)


class AssessmentQuestionListCreateView(APIView):
    """GET/POST /api/v1/assessments/{assessment_id}/questions/"""

    serializer_class = AssessmentQuestionSerializer
    permission_classes = [IsAuthenticatedAndActive]
    course_permission_codes_by_method = {
        "GET": [
            "assessments.create",
            "assessments.update",
            "assessments.delete",
            "assessments.publish",
        ],
        "POST": ["assessments.update"],
    }

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticatedAndActive(), CanManageCourseContent()]
        return super().get_permissions()

    def get(self, request, assessment_id):
        a = get_object_or_404(Assessment, pk=assessment_id)
        qs = a.assessment_questions.select_related("question").all()

        if _can_manage(request, a.course_offering, self):
            return success_response(
                data=AssessmentQuestionSerializer(qs, many=True).data
            )
        return success_response(
            data=AssessmentQuestionStudentSerializer(qs, many=True).data
        )

    def post(self, request, assessment_id):
        a = get_object_or_404(Assessment, pk=assessment_id)
        self.check_object_permissions(request, a.course_offering)

        question_ids = (
            request.data.getlist("question_ids")
            if hasattr(request.data, "getlist")
            else request.data.get("question_ids")
        )
        if question_ids:
            return self._bulk_attach(request, a, question_ids)

        serializer = AssessmentQuestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        question_id = serializer.validated_data.pop("question_id")
        try:
            question = Question.objects.get(pk=question_id, deleted_at__isnull=True)
        except Question.DoesNotExist:
            return error_response("Question not found.", status_code=400)

        if question.question_bank.course_id != a.course_offering.course_id:
            return error_response(
                "This question belongs to a different course question bank.",
                status_code=403,
            )

        if AssessmentQuestion.objects.filter(assessment=a, question=question).exists():
            return error_response(
                "Question already added to this assessment.", status_code=409
            )

        next_position = (
            a.assessment_questions.order_by("-position")
            .values_list("position", flat=True)
            .first()
            or 0
        ) + 1

        aq = AssessmentQuestion.objects.create(
            assessment=a,
            question=question,
            position=serializer.validated_data.get("position", next_position),
            points=serializer.validated_data.get("points", question.default_points),
        )
        a.recompute_total_points()
        return success_response(
            data=AssessmentQuestionSerializer(aq).data,
            message="Question added to assessment.",
            status=status.HTTP_201_CREATED,
        )

    def _bulk_attach(self, request, a, question_ids):
        if isinstance(question_ids, str):
            question_ids = [question_ids]

        next_position = (
            a.assessment_questions.order_by("-position")
            .values_list("position", flat=True)
            .first()
            or 0
        ) + 1
        existing = set(a.assessment_questions.values_list("question_id", flat=True))
        created = []

        for qid in question_ids:
            try:
                qid = UUID(str(qid))
            except (ValueError, TypeError, AttributeError):
                continue
            if qid in existing:
                continue
            try:
                question = Question.objects.get(pk=qid, deleted_at__isnull=True)
            except Question.DoesNotExist:
                continue
            if question.question_bank.course_id != a.course_offering.course_id:
                continue
            created.append(
                AssessmentQuestion.objects.create(
                    assessment=a,
                    question=question,
                    position=next_position,
                    points=question.default_points,
                )
            )
            next_position += 1
            existing.add(qid)

        if created:
            a.recompute_total_points()
        return success_response(
            data=AssessmentQuestionSerializer(created, many=True).data,
            message=f"{len(created)} questions added to assessment.",
            status=status.HTTP_201_CREATED,
        )


class AssessmentQuestionDetailView(APIView):
    """PATCH/DELETE /api/v1/assessments/{assessment_id}/questions/{aq_id}/"""

    serializer_class = AssessmentQuestionSerializer
    permission_classes = [IsAuthenticatedAndActive, CanManageCourseContent]
    required_course_permissions = ["assessments.update"]

    def _get(self, assessment_id, aq_id):
        return get_object_or_404(
            AssessmentQuestion,
            pk=aq_id,
            assessment_id=assessment_id,
        )

    def patch(self, request, assessment_id, aq_id):
        aq = self._get(assessment_id, aq_id)
        self.check_object_permissions(request, aq.assessment.course_offering)
        serializer = AssessmentQuestionSerializer(aq, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.validated_data.pop("question_id", None)
        serializer.save()
        aq.assessment.recompute_total_points()
        return success_response(data=AssessmentQuestionSerializer(aq).data)

    def delete(self, request, assessment_id, aq_id):
        aq = self._get(assessment_id, aq_id)
        self.check_object_permissions(request, aq.assessment.course_offering)
        assessment = aq.assessment
        aq.delete()
        assessment.recompute_total_points()
        return success_response(message="Question removed from assessment.")
