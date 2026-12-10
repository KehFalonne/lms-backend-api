"""
Calendar events — CRUD.

Also enforces: lecturers can only create events for courses they teach
(or globally if admin).
"""

from django.shortcuts import get_object_or_404
from rest_framework import filters, status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.calendar.models import CalendarEvent
from apps.calendar.serializers import CalendarEventSerializer
from apps.common.responses import error_response, success_response
from apps.courses.models import CourseInstructor, CourseOffering
from apps.courses.permissions import has_course_scope_permission


def _can_manage_events(user) -> bool:
    return user.has_global_permission_code("calendar.manage")


def _is_instructor_of(user, offering_id) -> bool:
    return CourseInstructor.objects.filter(
        course_offering_id=offering_id,
        user=user,
    ).exists() or has_course_scope_permission(
        user, offering_id, "calendar.manage"
    )


class CalendarEventListCreateView(APIView):
    """GET/POST /api/v1/calendar-events/"""

    serializer_class = CalendarEventSerializer
    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request):
        qs = CalendarEvent.objects.select_related(
            "course_offering__course", "created_by"
        )

        # Date range
        from_str = request.query_params.get("from")
        to_str = request.query_params.get("to")
        if from_str:
            qs = qs.filter(end_at__gte=from_str)
        if to_str:
            qs = qs.filter(start_at__lte=to_str)

        # Course filter
        offering = request.query_params.get("courseOfferingId")
        if offering:
            qs = qs.filter(course_offering_id=offering)

        # Non-admin non-lecturer users see only events in their courses
        if not request.user.has_global_role("SUPER_ADMIN", "UNIVERSITY_ADMIN"):
            if request.user.has_global_permission_code("calendar.manage"):
                instructor_offerings = CourseInstructor.objects.filter(
                    user=request.user
                ).values_list("course_offering_id", flat=True)
                scoped_offerings = request.user.user_roles.filter(
                    scope_type="COURSE",
                    role__role_permissions__permission__code="calendar.manage",
                ).values_list("course_offering_id", flat=True)
                offering_ids = set(instructor_offerings) | set(scoped_offerings)
            else:
                scoped_offerings = request.user.user_roles.filter(
                    scope_type="COURSE",
                    role__role_permissions__permission__code="calendar.manage",
                ).values_list("course_offering_id", flat=True)
                if scoped_offerings:
                    offering_ids = set(scoped_offerings)
                else:
                    from apps.courses.models import CourseEnrollment, EnrollmentStatus

                    offering_ids = CourseEnrollment.objects.filter(
                        student=request.user,
                        status=EnrollmentStatus.ACTIVE,
                    ).values_list("course_offering_id", flat=True)
            qs = qs.filter(course_offering_id__in=offering_ids)

        return success_response(data=CalendarEventSerializer(qs, many=True).data)

    def post(self, request):
        serializer = CalendarEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        offering_id = serializer.validated_data.pop("course_offering_id", None)

        is_global_admin = request.user.has_global_role(
            "SUPER_ADMIN", "UNIVERSITY_ADMIN"
        )
        can_manage_course_event = (
            offering_id
            and request.user.has_course_permission_code(offering_id, "calendar.manage")
            and _is_instructor_of(request.user, offering_id)
        )
        can_manage_personal_event = _can_manage_events(request.user)
        if not (
            is_global_admin
            or can_manage_course_event
            or (offering_id is None and can_manage_personal_event)
        ):
            return error_response(
                "You don't have permission to create this calendar event.",
                status_code=403,
            )

        offering = None
        if offering_id:
            try:
                offering = CourseOffering.objects.get(pk=offering_id)
            except CourseOffering.DoesNotExist:
                return error_response("Course offering not found.", status_code=400)

        event = CalendarEvent.objects.create(
            course_offering=offering,
            created_by=request.user,
            **serializer.validated_data,
        )
        return success_response(
            data=CalendarEventSerializer(event).data,
            message="Event created.",
            status=status.HTTP_201_CREATED,
        )


class CalendarEventDetailView(APIView):
    """PATCH/DELETE /api/v1/calendar-events/{id}/"""

    serializer_class = CalendarEventSerializer
    permission_classes = [IsAuthenticatedAndActive]

    def _get(self, pk):
        return get_object_or_404(CalendarEvent, pk=pk)

    def _can_edit(self, user, event: CalendarEvent) -> bool:
        if user.is_superuser or user.has_global_role(
            "SUPER_ADMIN", "UNIVERSITY_ADMIN"
        ):
            return True
        if event.created_by_id == user.id:
            return True
        return bool(
            event.course_offering_id
            and user.has_course_permission_code(
                event.course_offering_id, "calendar.manage"
            )
            and _is_instructor_of(user, event.course_offering_id)
        )

    def patch(self, request, pk):
        event = self._get(pk)
        if not self._can_edit(request.user, event):
            return error_response("Not allowed.", status_code=403)

        serializer = CalendarEventSerializer(event, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.validated_data.pop("course_offering_id", None)
        for k, v in serializer.validated_data.items():
            setattr(event, k, v)
        event.save()
        return success_response(data=CalendarEventSerializer(event).data)

    def delete(self, request, pk):
        event = self._get(pk)
        if not self._can_edit(request.user, event):
            return error_response("Not allowed.", status_code=403)
        event.delete()
        return success_response(message="Event deleted.")
