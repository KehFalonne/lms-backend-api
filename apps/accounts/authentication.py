from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.accounts.models import UserSession
from apps.university.services.settings_service import PlatformSettings

class SessionJWTAuthentication(JWTAuthentication):
    """Authenticate JWTs and enforce active-session and idle-timeout policy."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)

        session_id = validated_token.get("session_id")
        if not session_id:
            raise AuthenticationFailed("Session expired or revoked.", code="session_revoked")

        session = UserSession.objects.filter(
            id=session_id,
            user=user,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if not session:
            raise AuthenticationFailed("Session expired or revoked.", code="session_revoked")

        timeout = PlatformSettings.get("security.session_timeout_minutes", {})
        timeout_minutes = timeout.get("minutes", 480)
        now = timezone.now()
        if session.last_activity_at <= now - timedelta(minutes=timeout_minutes):
            raise AuthenticationFailed("Session expired due to inactivity.", code="session_idle")

        UserSession.objects.filter(pk=session.pk).update(last_activity_at=now)
        return user
