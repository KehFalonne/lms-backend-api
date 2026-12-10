"""
CA exam workflow views.
"""

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.views import APIView

from apps.accounts.models import StaffProfile
from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.assessments.models import Assessment
from apps.assessments.models import AssessmentAttempt, AttemptStatus, CAInvigilatorAction
from apps.assessments.serializers import (
    AssessmentSerializer,
    AttemptDetailSerializer,
    InvigilatorActionSerializer,
)
from apps.assessments.services.access_service import (
    AccessError,
    AssessmentAccessService,
)
from apps.common.responses import error_response, success_response


def _is_administrator(user) -> bool:
    return user.is_superuser or user.has_global_role(
        "SUPER_ADMIN", "UNIVERSITY_ADMIN"
    )


def _is_staff_profile_user(user) -> bool:
    return StaffProfile.objects.filter(user_id=user.id).exists()


def _can_issue_code(user, assessment) -> bool:
    """Global admins or the appointed invigilator may issue CA codes."""
    return (
        _is_administrator(user)
        or (
            _is_staff_profile_user(user)
            and assessment.ca_invigilator_id == user.id
        )
    )


class EnterAssessmentCodeView(APIView):
    """
    POST /api/v1/assessments/{id}/enter-with-code/
    Body: { "code": "ABC123" }
    """

    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive]

    def post(self, request, pk):
        assessment = get_object_or_404(Assessment, pk=pk)
        code = (request.data.get("code") or "").strip()
        if not code:
            return error_response("code is required.", status_code=400)

        try:
            attempt = AssessmentAccessService.enter_with_code(
                assessment=assessment,
                student=request.user,
                code=code,
                request=request,
            )
        except AccessError as exc:
            return error_response(
                exc.args[0], status_code=400, errors={"code": [exc.code]}
            )

        return success_response(
            data=AttemptDetailSerializer(attempt).data,
            message="Attempt started.",
            status=201,
        )


class GenerateAccessCodeView(APIView):
    """
    POST /api/v1/assessments/{id}/generate-code/
    Admin/staff/invigilator only. Generates a new code and returns the raw
    value (which the invigilator then shares with students).
    """

    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive]

    def post(self, request, pk):
        assessment = get_object_or_404(Assessment, pk=pk)

        # Only administrators, staff, or the appointed invigilator may issue
        # the session code. Course lecturers configure the assignment
        # separately.
        if not _can_issue_code(request.user, assessment):
            return error_response("Only an administrator, staff, or the assigned invigilator may generate the CA code.", status_code=403)

        raw = AssessmentAccessService.generate_and_set_code(assessment)
        return success_response(
            data={"code": raw},
            message="New access code generated. Share it with students at exam start.",
        )

class SetAccessCodeView(APIView):
    """POST /api/v1/assessments/{id}/set-code/  Body: {code}"""

    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive]

    def post(self, request, pk):
        assessment = get_object_or_404(Assessment, pk=pk)

        if not _can_issue_code(request.user, assessment):
            return error_response("Not allowed.", status_code=403)

        code = (request.data.get("code") or "").strip()
        if not code or len(code) < 4:
            return error_response(
                "Access code must be at least 4 characters.", status_code=400
            )

        AssessmentAccessService.set_code(assessment, code)
        return success_response(message="Access code set.")


class CAInvigilatorListView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        if not _is_administrator(request.user):
            return error_response("Not allowed.", status_code=403)
        users = User.objects.filter(
            staff_profile__isnull=False, is_active=True, status="ACTIVE"
        ).order_by("first_name", "last_name")
        return success_response(
            data=[
                {
                    "id": str(user.id),
                    "universityId": user.university_id,
                    "firstName": user.first_name,
                    "lastName": user.last_name,
                    "email": user.email,
                }
                for user in users
            ]
        )


class AssignCAInvigilatorView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def patch(self, request, pk):
        if not _is_administrator(request.user):
            return error_response("Only administrators may assign CA invigilators.", status_code=403)

        assessment = get_object_or_404(Assessment, pk=pk)
        invigilator_id = request.data.get("invigilatorId", request.data.get("invigilator_id"))
        if invigilator_id:
            invigilator = get_object_or_404(
                StaffProfile.objects.select_related("user"),
                user_id=invigilator_id,
                user__is_active=True,
                user__status="ACTIVE",
            ).user
        else:
            invigilator = None

        assessment.ca_invigilator = invigilator
        assessment.save(update_fields=["ca_invigilator", "updated_at"])
        return success_response(
            data={
                "assessmentId": str(assessment.id),
                "invigilator": (
                    {"id": str(invigilator.id), "name": invigilator.get_full_name()}
                    if invigilator
                    else None
                ),
            },
            message="CA invigilator assignment updated.",
        )


class CAInvigilatorSessionsView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request):
        if not (_is_administrator(request.user) or _is_staff_profile_user(request.user)):
            return error_response("Not allowed.", status_code=403)
        assessments = (
            Assessment.objects.filter(proctoring_enabled=True)
            .select_related("ca_invigilator", "course_offering__course")
        )
        if not _is_administrator(request.user):
            assessments = assessments.filter(ca_invigilator=request.user)
        assessments = (
            assessments.annotate(
                entered_count=Count("attempts", distinct=True),
                in_progress_count=Count(
                    "attempts",
                    filter=Q(
                        attempts__status__in=[
                            AttemptStatus.IN_PROGRESS,
                            AttemptStatus.PAUSED,
                        ]
                    ),
                    distinct=True,
                ),
                submitted_count=Count(
                    "attempts",
                    filter=Q(
                        attempts__status__in=[
                            AttemptStatus.SUBMITTED,
                            AttemptStatus.AUTO_GRADED,
                            AttemptStatus.MANUAL_GRADING,
                            AttemptStatus.GRADED,
                        ]
                    ),
                    distinct=True,
                ),
                flags_count=Count("attempts__proctoring_events", distinct=True),
            )
            .order_by("-created_at")
        )
        data = []
        for assessment in assessments:
            data.append(
                {
                    "id": str(assessment.id),
                    "title": assessment.title,
                    "courseId": str(assessment.course_offering_id),
                    "courseCode": assessment.course_offering.course.code,
                    "courseTitle": assessment.course_offering.course.title,
                    "assessmentType": assessment.assessment_type,
                    "status": assessment.status,
                    "caOpensAt": (
                        assessment.ca_opens_at.isoformat()
                        if assessment.ca_opens_at
                        else None
                    ),
                    "caLastEntryAt": (
                        assessment.ca_last_entry_at.isoformat()
                        if assessment.ca_last_entry_at
                        else None
                    ),
                    "availableFrom": (
                        assessment.available_from.isoformat()
                        if assessment.available_from
                        else None
                    ),
                    "availableUntil": (
                        assessment.available_until.isoformat()
                        if assessment.available_until
                        else None
                    ),
                    "timeLimitMinutes": assessment.time_limit_minutes,
                    "codeIssued": bool(assessment.access_code_hash),
                    "proctoringEnabled": assessment.proctoring_enabled,
                    "invigilator": (
                        {
                            "id": str(assessment.ca_invigilator_id),
                            "name": assessment.ca_invigilator.get_full_name(),
                        }
                        if assessment.ca_invigilator
                        else None
                    ),
                    "attemptStats": {
                        "enteredCount": assessment.entered_count,
                        "inProgressCount": assessment.in_progress_count,
                        "submittedCount": assessment.submitted_count,
                        "flagsCount": assessment.flags_count,
                    },
                }
            )
        return success_response(data=data)


class CAMonitoringView(APIView):
    permission_classes = [IsAuthenticatedAndActive]

    def _assessment(self, pk):
        return get_object_or_404(
            Assessment.objects.select_related(
                "ca_invigilator", "course_offering__course"
            ),
            pk=pk,
        )

    def _allowed(self, request, assessment):
        return _is_administrator(request.user) or (
            _is_staff_profile_user(request.user)
            and assessment.ca_invigilator_id == request.user.id
        )

    def get(self, request, pk):
        assessment = self._assessment(pk)
        if not self._allowed(request, assessment):
            return error_response("Only the assigned invigilator or an administrator may monitor this CA.", status_code=403)

        attempts = (
            AssessmentAttempt.objects.filter(assessment=assessment)
            .select_related("student")
            .prefetch_related("proctoring_events", "answers")
            .order_by("student__last_name", "student__first_name")
        )
        question_count = assessment.assessment_questions.count()
        students = []
        for attempt in attempts:
            events = attempt.proctoring_events.all()
            served = attempt.served_questions or []
            students.append(
                {
                    "id": str(attempt.id),
                    "student": {
                        "id": str(attempt.student_id),
                        "universityId": attempt.student.university_id,
                        "firstName": attempt.student.first_name,
                        "lastName": attempt.student.last_name,
                    },
                    "status": attempt.status,
                    "startedAt": attempt.started_at.isoformat(),
                    "lastHeartbeatAt": (
                        attempt.last_heartbeat_at.isoformat()
                        if attempt.last_heartbeat_at
                        else None
                    ),
                    "violationCount": len(events),
                    "answeredCount": attempt.answers.count(),
                    "totalQuestions": len(served) if served else question_count,
                    "latestEvent": (
                        {
                            "type": events[0].event_type,
                            "createdAt": events[0].created_at.isoformat(),
                        }
                        if events
                        else None
                    ),
                }
            )
        submitted_statuses = {
            AttemptStatus.SUBMITTED,
            AttemptStatus.AUTO_GRADED,
            AttemptStatus.MANUAL_GRADING,
            AttemptStatus.GRADED,
        }
        in_progress_statuses = {AttemptStatus.IN_PROGRESS, AttemptStatus.PAUSED}
        summary = {
            "enteredCount": len(students),
            "inProgressCount": sum(
                1 for a in attempts if a.status in in_progress_statuses
            ),
            "submittedCount": sum(
                1 for a in attempts if a.status in submitted_statuses
            ),
            "flaggedCount": sum(s["violationCount"] for s in students),
        }
        return success_response(
            data={
                "assessment": AssessmentSerializer(assessment).data,
                "courseOffering": {
                    "id": str(assessment.course_offering_id),
                    "courseCode": assessment.course_offering.course.code,
                    "courseTitle": assessment.course_offering.course.title,
                },
                "invigilator": (
                    {
                        "id": str(assessment.ca_invigilator_id),
                        "name": assessment.ca_invigilator.get_full_name(),
                    }
                    if assessment.ca_invigilator
                    else None
                ),
                "summary": summary,
                "students": students,
            }
        )

    def post(self, request, pk):
        assessment = self._assessment(pk)
        if not self._allowed(request, assessment):
            return error_response("Only the assigned invigilator or an administrator may control this CA.", status_code=403)
        serializer = InvigilatorActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        attempt = get_object_or_404(
            AssessmentAttempt.objects.select_related("assessment", "student"),
            pk=request.data.get("attempt_id") or request.data.get("attemptId"),
            assessment=assessment,
        )
        action = serializer.validated_data["action"]
        if attempt.status not in (AttemptStatus.IN_PROGRESS, AttemptStatus.PAUSED):
            return error_response(
                "Actions can only be applied while the attempt is active or paused.",
                status_code=400,
            )
        if action == "PAUSE":
            attempt.status = AttemptStatus.PAUSED
        elif action == "RESUME":
            if attempt.status == AttemptStatus.PAUSED:
                attempt.status = AttemptStatus.IN_PROGRESS
        elif action == "TERMINATE":
            attempt.status = AttemptStatus.INVALIDATED
        elif action == "FORCE_SUBMIT":
            attempt.submitted_at = timezone.now()
            attempt.status = AttemptStatus.SUBMITTED
            attempt.save(update_fields=["status", "submitted_at", "updated_at"])
            from apps.assessments.services.auto_grading_service import AutoGradingService

            AutoGradingService.grade_attempt(attempt=attempt)
        elif action == "RESET_LOCKDOWN":
            pass
        elif action == "MESSAGE":
            from apps.notifications.services.notification_service import NotificationService

            NotificationService.push(
                recipient=attempt.student,
                type="CA_INVIGILATOR_MESSAGE",
                title="Message from your CA invigilator",
                message=serializer.validated_data["message"],
                entity_type="assessment_attempt",
                entity_id=attempt.id,
            )

        if action != "FORCE_SUBMIT":
            attempt.save(update_fields=["status", "submitted_at", "updated_at"])
        audit = CAInvigilatorAction.objects.create(
            attempt=attempt,
            actor=request.user,
            action=action,
            detail={"message": serializer.validated_data.get("message", "")},
        )
        from apps.notifications.services.notification_service import NotificationService

        NotificationService.broadcast_user_event(
            user_id=attempt.student_id,
            event_type="ca.monitoring.updated",
            payload={
                "assessmentId": str(assessment.id),
                "attemptId": str(attempt.id),
                "action": action,
                "status": attempt.status,
                "message": serializer.validated_data.get("message", ""),
            },
        )
        if assessment.ca_invigilator_id and assessment.ca_invigilator_id != request.user.id:
            NotificationService.broadcast_user_event(
                user_id=assessment.ca_invigilator_id,
                event_type="ca.monitoring.updated",
                payload={
                    "assessmentId": str(assessment.id),
                    "attemptId": str(attempt.id),
                    "action": action,
                    "status": attempt.status,
                    "message": serializer.validated_data.get("message", ""),
                },
            )
        return success_response(
            data={
                "actionId": str(audit.id),
                "attemptId": str(attempt.id),
                "status": attempt.status,
            },
            message="Invigilator action applied.",
        )
