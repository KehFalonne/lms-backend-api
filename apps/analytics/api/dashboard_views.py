from rest_framework.views import APIView

from apps.accounts.permissions import (
    HasGlobalPermissionCode,
    IsAuthenticatedAndActive,
)
from apps.analytics.services.dashboard_service import DashboardService
from apps.common.responses import success_response
from apps.common.feature_flags import FeatureEnabled


class StudentDashboardView(APIView):
    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.student_analytics")]

    def get(self, request):
        return success_response(data=DashboardService.student_dashboard(request.user))


class LecturerDashboardView(APIView):
    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request):
        return success_response(data=DashboardService.lecturer_dashboard(request.user))


class AdminDashboardView(APIView):
    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive, HasGlobalPermissionCode]
    required_permissions = ["analytics.view"]

    def get(self, request):
        return success_response(data=DashboardService.admin_dashboard())


class AdminStatsView(APIView):
    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive, HasGlobalPermissionCode]
    required_permissions = ["analytics.view"]

    def get(self, request):
        data = DashboardService.admin_dashboard()
        return success_response(data=data["totals"])
