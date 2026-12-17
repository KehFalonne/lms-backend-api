from django.urls import path
from rest_framework.routers import DefaultRouter

from .api.department_views import DepartmentViewSet
from .api.faculty_views import FacultyViewSet
from .api.programme_views import ProgrammeViewSet
from .api.public_views import PublicCatalogueView
from .api.settings_views import PlatformSettingsView, PublicSettingsView

router = DefaultRouter()
router.register(r"faculties", FacultyViewSet, basename="faculty")
router.register(r"departments", DepartmentViewSet, basename="department")
router.register(r"programmes", ProgrammeViewSet, basename="programme")

urlpatterns = [
    *router.urls,
    path("public/catalogue/", PublicCatalogueView.as_view(), name="public-catalogue"),
    path("settings/", PlatformSettingsView.as_view(), name="platform-settings"),
    path("settings/public/", PublicSettingsView.as_view(), name="public-settings"),
]
