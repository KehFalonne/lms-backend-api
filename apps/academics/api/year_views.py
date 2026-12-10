from django.db.models import Count
from django.db import transaction
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action

from apps.accounts.permissions import HasGlobalPermissionCode, IsAuthenticatedAndActive
from apps.common.responses import success_response
from apps.academics.models import AcademicYear, AcademicYearStatus
from apps.academics.serializers import AcademicYearSerializer
from apps.audit.services.audit_service import AuditService


class AcademicYearViewSet(viewsets.ModelViewSet):
    queryset = AcademicYear.objects.annotate(
        semester_count=Count("semesters", distinct=True)
    ).all()
    serializer_class = AcademicYearSerializer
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
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["name"]
    ordering_fields = ["name", "start_date", "created_at"]
    ordering = ["-start_date"]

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
        instance = serializer.save()
        fresh = self.get_queryset().get(pk=instance.pk)
        return success_response(
            data=self.get_serializer(fresh).data,
            message="Academic year created successfully.",
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        fresh = self.get_queryset().get(pk=instance.pk)
        return success_response(
            data=self.get_serializer(fresh).data,
            message="Academic year updated successfully.",
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return success_response(message="Academic year deleted successfully.")

    @action(detail=True, methods=["post"], url_path="set-current")
    @transaction.atomic
    def set_current(self, request, pk=None):
        """POST /academic-years/{id}/set-current/"""
        year = self.get_object()
        previous_current = list(
            AcademicYear.objects.filter(is_current=True).values_list("name", flat=True)
        )
        # Save each previous year individually so the audit signal records
        # the ACTIVE -> COMPLETED flip per entity.
        for prev in AcademicYear.objects.filter(is_current=True):
            prev.is_current = False
            prev.status = AcademicYearStatus.COMPLETED
            prev.save(update_fields=["is_current", "status", "updated_at"])
        year.is_current = True
        year.status = AcademicYearStatus.ACTIVE
        year._skip_audit_log = True
        year.save(update_fields=["is_current", "status", "updated_at"])
        AuditService.record(
            action="ACADEMIC_YEAR_SET_CURRENT",
            actor=request.user,
            entity_type="AcademicYear",
            entity_id=year.id,
            request=request,
            metadata={"previous_current": previous_current},
        )
        fresh = self.get_queryset().get(pk=year.pk)
        return success_response(
            data=self.get_serializer(fresh).data,
            message=f"{year.name} is now the current academic year.",
        )
