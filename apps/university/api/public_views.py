from django.core.cache import cache
from django.db.models import Prefetch
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.university.models import Department, EntityStatus, Faculty, Programme


class PublicCatalogueView(APIView):
    """GET public university catalogue for the landing page."""

    permission_classes = [AllowAny]

    @staticmethod
    def _programme_payload(programme: Programme) -> dict:
        return {
            "id": str(programme.id),
            "code": programme.code,
            "name": programme.name,
            "degreeType": programme.degree_type,
            "durationYears": programme.duration_years,
            "totalCredits": programme.total_credits,
        }

    @staticmethod
    def _department_payload(department: Department) -> dict:
        return {
            "id": str(department.id),
            "code": department.code,
            "name": department.name,
            "description": department.description,
            "programmes": [
                PublicCatalogueView._programme_payload(programme)
                for programme in department.programmes.all()
            ],
        }

    @staticmethod
    def _faculty_payload(faculty: Faculty) -> dict:
        return {
            "id": str(faculty.id),
            "code": faculty.code,
            "name": faculty.name,
            "description": faculty.description,
            "departments": [
                PublicCatalogueView._department_payload(department)
                for department in faculty.departments.all()
            ],
        }

    def get(self, request):
        cache_key = "public_catalogue:v1"
        faculties = cache.get(cache_key)
        if faculties is None:
            faculty_queryset = Faculty.objects.filter(
                status=EntityStatus.ACTIVE,
                deleted_at__isnull=True,
            ).prefetch_related(
                Prefetch(
                    "departments",
                    queryset=Department.objects.filter(
                        status=EntityStatus.ACTIVE,
                        deleted_at__isnull=True,
                    ).prefetch_related(
                        Prefetch(
                            "programmes",
                            queryset=Programme.objects.filter(
                                status=EntityStatus.ACTIVE,
                                deleted_at__isnull=True,
                            ).order_by("code"),
                        )
                    ),
                )
            ).order_by("code")
            faculties = [
                self._faculty_payload(faculty) for faculty in faculty_queryset
            ]
            cache.set(cache_key, faculties, 60)
        return success_response(data={"faculties": faculties})
