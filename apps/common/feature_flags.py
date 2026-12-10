"""Feature-flag enforcement — permission class factory + helper."""

from rest_framework.permissions import BasePermission


def feature_enabled(flag_key: str) -> bool:
    from apps.university.services.settings_service import PlatformSettings

    return PlatformSettings.is_enabled(flag_key)


def FeatureEnabled(flag_key: str):
    """Return a DRF permission class that 403s when the flag is off."""

    class _FeatureEnabled(BasePermission):
        def has_permission(self, request, view):
            if feature_enabled(flag_key):
                return True
            self.message = "This feature is currently disabled by the administrator."
            return False

    _FeatureEnabled.__name__ = f"FeatureEnabled_{flag_key}"
    return _FeatureEnabled
