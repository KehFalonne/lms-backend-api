"""
Write-only API for creating audit records.

Callers pass a plain dict — sensitive values must be redacted by the
caller (per database doc §22.1 "never store passwords or secrets").

By default failures are logged and swallowed (fail-open); with
AUDIT_FAIL_CLOSED=True validation and write failures raise, so the
user operation fails when it cannot be audited.
"""

import logging
import re
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from django.conf import settings

from apps.audit.models import AuditLog
from apps.common.audit_context import get_audit_request
from apps.common.ip_utils import resolve_client_ip

logger = logging.getLogger(__name__)

# Keys we never persist
SENSITIVE_KEY_PATTERN = re.compile(
    r"password|token|secret|api.?key|authorization|cookie", re.IGNORECASE
)


def _fail_closed() -> bool:
    return bool(getattr(settings, "AUDIT_FAIL_CLOSED", False))


def _redact(data):
    if isinstance(data, dict):
        return {
            key: "***REDACTED***"
            if SENSITIVE_KEY_PATTERN.search(str(key))
            else _redact(value)
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [_redact(value) for value in data]
    if isinstance(data, tuple):
        return [_redact(value) for value in data]
    if isinstance(data, (date, datetime, time)):
        return data.isoformat()
    if isinstance(data, (Decimal, UUID)):
        return str(data)
    return data


class AuditService:

    @staticmethod
    def record(
        *,
        action: str,
        actor=None,
        entity_type: str = "",
        entity_id=None,
        old_values: dict | None = None,
        new_values: dict | None = None,
        request=None,
        metadata: dict | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> AuditLog | None:
        if not action:
            message = "Audit action is required"
            if _fail_closed():
                raise ValueError(message)
            logger.error(message)
            return None
        action = action[:80]
        entity_type = " ".join(str(entity_type or "").split())[:80]
        if len(entity_type) > 80:
            message = "Audit entity type must be at most 80 characters"
            if _fail_closed():
                raise ValueError(message)
            logger.error(message)
            return None

        try:
            ip = ip_address
            ua = user_agent or ""
            extra_metadata = None
            # Signal receivers and services record without passing the request —
            # fall back to the per-request context set by the audit middleware.
            request = request or get_audit_request()
            if request:
                ip = ip or resolve_client_ip(request)
                ua = ua or (request.META.get("HTTP_USER_AGENT") or "")[:500]
                if actor is None and getattr(request, "user", None):
                    if request.user.is_authenticated:
                        actor = request.user
                if actor is None:
                    force_user = getattr(request, "_force_auth_user", None)
                    if force_user and force_user.is_authenticated:
                        actor = force_user
                request_id = getattr(request, "id", None)
                if request_id:
                    extra_metadata = {"request_id": request_id}

            if ip:
                from django.core.exceptions import ValidationError
                from django.core.validators import validate_ipv46_address

                try:
                    validate_ipv46_address(ip)
                except ValidationError:
                    logger.warning("Invalid client IP omitted from audit log %s", action)
                    ip = None

            if extra_metadata:
                merged = dict(metadata or {})
                merged.setdefault("request_id", extra_metadata["request_id"])
                metadata = merged

            return AuditLog.objects.create(
                actor=actor,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                old_values=_redact(old_values),
                new_values=_redact(new_values),
                ip_address=ip or None,
                user_agent=ua[:500],
                metadata=_redact(metadata or {}),
            )
        except Exception:
            logger.exception("Failed to record audit log %s", action)
            if _fail_closed():
                raise
            return None
