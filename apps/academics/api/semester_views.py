from django.db import transaction
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action

from apps.accounts.permissions import HasGlobalPermissionCode, IsAuthenticatedAndActive
from apps.common.responses import success_response
from apps.academics.models import AcademicYear, Semester, SemesterStatus
from apps.academics.serializers import SemesterSerializer
from apps.audit.services.audit_service import AuditService


class SemesterViewSet(viewsets.ModelViewSet):
    queryset = Semester.objects.select_related("academic_year").all()
    serializer_class = SemesterSerializer
    permission_classes = [IsAuthenticatedAndActive, HasGlobalPermissionCode]
    permission_codes_by_action = {
        "list": ["academics.view"],
        "retrieve": ["academics.view"],
        "create": ["academics.manage"],
        "update": ["academics.manage"],
        "partial_update": ["academics.manage"],
        "destroy": ["academics.manage"],
        "set_current": ["academics.manage"],
    }
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_fields = ["academic_year", "status", "is_current"]
    search_fields = ["name", "code", "academic_year__name"]
    ordering = ["academic_year__name", "sequence"]

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(
                self.get_serializer(page, many=True).data
            )
        return success_response(data=self.get_serializer(qs, many=True).data)

    def retrieve(self, request, *args, **kwargs):
        return success_response(data=self.get_serializer(self.get_object()).data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        year_id = serializer.validated_data.pop("academic_year_id")
        try:
            year = AcademicYear.objects.get(pk=year_id)
        except AcademicYear.DoesNotExist:
            return success_response(
                message="Academic year not found.",
                status=status.HTTP_400_BAD_REQUEST,
            )
        instance = Semester.objects.create(
            academic_year=year, **serializer.validated_data
        )
        return success_response(
            data=self.get_serializer(instance).data,
            message="Semester created successfully.",
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        year_id = serializer.validated_data.pop("academic_year_id", None)
        if year_id:
            try:
                instance.academic_year = AcademicYear.objects.get(pk=year_id)
            except AcademicYear.DoesNotExist:
                return success_response(
                    message="Academic year not found.",
                    status=status.HTTP_400_BAD_REQUEST,
                )
        for k, v in serializer.validated_data.items():
            setattr(instance, k, v)
        instance.save()
        return success_response(
            data=self.get_serializer(instance).data,
            message="Semester updated successfully.",
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return success_response(message="Semester deleted successfully.")

    @action(detail=True, methods=["post"], url_path="set-current")
    @transaction.atomic
    def set_current(self, request, pk=None):
        """POST /semesters/{id}/set-current/"""
        semester = self.get_object()
        previous_current = list(
            Semester.objects.filter(
                academic_year=semester.academic_year, is_current=True
            ).values_list("name", flat=True)
        )
        # Save each previous semester individually so the audit signal
        # records the ACTIVE -> COMPLETED flip per entity.
        for prev in Semester.objects.filter(
            academic_year=semester.academic_year, is_current=True
        ):
            prev.is_current = False
            prev.status = SemesterStatus.COMPLETED
            prev.save(update_fields=["is_current", "status", "updated_at"])

        semester.is_current = True
        semester.status = SemesterStatus.ACTIVE
        semester._skip_audit_log = True
        semester.save(update_fields=["is_current", "status", "updated_at"])
        AuditService.record(
            action="SEMESTER_SET_CURRENT",
            actor=request.user,
            entity_type="Semester",
            entity_id=semester.id,
            request=request,
            metadata={"previous_current": previous_current},
        )
        return success_response(
            data=self.get_serializer(semester).data,
            message=f"{semester.name} is now the current semester.",
        )
