"""Platform settings API — admin management + public flags."""

import json
import uuid
from datetime import datetime

from django.db import transaction
from django.utils.dateparse import parse_date
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.accounts.permissions import (
    HasGlobalPermissionCode,
    IsAuthenticatedAndActive,
)
from apps.common.responses import error_response, success_response
from apps.files.models import File, FileStatus
from apps.files.services.file_service import FileService
from apps.university.services.settings_service import DEFAULTS, PlatformSettings


def validate_application_opening_date(value):
    """Accept one optional calendar date for the next application opening."""
    opening_date = value.get("applicationOpensAt", value.get("application_opens_at"))
    if not isinstance(opening_date, str):
        return "Application opening date must be a date."
    if opening_date and parse_date(opening_date) is None:
        return "Enter a valid application opening date."
    return None


def normalize_admissions_value(value):
    """Convert old website-editor payloads to the single-date setting shape."""
    if not isinstance(value, dict):
        return value

    raw_date = value.get("applicationOpensAt", value.get("application_opens_at"))
    if raw_date is None and isinstance(value.get("dates"), list):
        for item in value["dates"]:
            if not isinstance(item, dict):
                continue
            label = item.get("label", "")
            display_value = item.get("value", "")
            if not isinstance(label, str) or not isinstance(display_value, str):
                continue
            label = label.casefold()
            if "application" not in label or "open" not in label:
                continue
            raw_date = display_value.strip()
            parsed = parse_date(raw_date)
            if parsed is None:
                for date_format in (
                    "%d %B %Y",
                    "%d %b %Y",
                    "%B %d, %Y",
                    "%b %d, %Y",
                ):
                    try:
                        parsed = datetime.strptime(raw_date, date_format).date()
                        break
                    except ValueError:
                        continue
            if parsed is not None:
                raw_date = parsed.isoformat()
                break
            raw_date = None

    if raw_date is None:
        existing = PlatformSettings.get("website.admissions", {})
        raw_date = (
            existing.get("applicationOpensAt", "")
            if isinstance(existing, dict)
            else ""
        )

    return {"applicationOpensAt": raw_date}


class PlatformSettingsView(APIView):
    """GET (admin) full settings / PATCH (admin) bulk or single update."""

    permission_classes = [IsAuthenticatedAndActive, HasGlobalPermissionCode]
    permission_codes_by_method = {
        "GET": ["settings.manage"],
        "PATCH": ["settings.manage"],
    }

    def get(self, request):
        return success_response(data={"settings": list(PlatformSettings.all_settings().values())})

    @transaction.atomic
    def patch(self, request):
        payload = request.data
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                return error_response("Request body must be a JSON object.", status_code=400)
        if not isinstance(payload, dict):
            return error_response("Request body must be a JSON object.", status_code=400)

        updates = payload.get("settings")
        if not isinstance(updates, list):
            return error_response("Expected {settings: [{key, value}]}", status_code=400)

        normalized_updates = []
        for item in updates:
            if not isinstance(item, dict):
                return error_response(
                    "Each setting update must be an object.", status_code=400
                )
            key = item.get("key")
            if not key or "value" not in item:
                return error_response(
                    "Each setting update requires a key and value.", status_code=400
                )
            if key not in DEFAULTS:
                return error_response(f"Unknown setting key: {key}", status_code=400)
            value = item["value"]
            if key == "website.admissions":
                value = normalize_admissions_value(value)
            expected = DEFAULTS[key]["value"]
            if not isinstance(value, dict) or value.keys() != expected.keys():
                return error_response(
                    f"Setting value for {key} must include fields: "
                    f"{', '.join(expected)}.",
                    status_code=400,
                )
            for field, default in expected.items():
                if type(value[field]) is not type(default):
                    return error_response(
                        f"Setting value for {key}.{field} has an invalid type.",
                        status_code=400,
                    )
                if (
                    key
                    in {
                        "institution.product_name",
                        "institution.session_label",
                    }
                    and isinstance(value[field], str)
                    and len(value[field]) > 100
                ):
                    return error_response(
                        f"Setting value for {key}.{field} must be 100 characters or fewer.",
                        status_code=400,
                    )
                if key == "institution.logo" and value[field]:
                    try:
                        uuid.UUID(value[field])
                    except (TypeError, ValueError):
                        return error_response(
                            "Institution logo must reference a valid uploaded file.",
                            status_code=400,
                        )
                    logo = File.objects.filter(
                        pk=value[field],
                        status=FileStatus.READY,
                        uploaded_by=request.user,
                        extension__in={"png", "jpg", "jpeg", "webp"},
                        mime_type__in={"image/png", "image/jpeg", "image/webp"},
                        size_bytes__lte=5 * 1024 * 1024,
                    ).first()
                    if logo is None:
                        return error_response(
                            "Institution logo must be an uploaded PNG, JPEG, or WebP image no larger than 5 MB.",
                            status_code=400,
                        )
                if field in {"mb", "minutes"} and value[field] <= 0:
                    return error_response(
                        f"Setting value for {key}.{field} must be greater than zero.",
                        status_code=400,
                    )
            if key == "website.admissions":
                validation_error = validate_application_opening_date(value)
                if validation_error:
                    return error_response(validation_error, status_code=400)
            normalized_updates.append({"key": key, "value": value})

        updated = []
        for item in normalized_updates:
            key = item["key"]
            if PlatformSettings.set(key, item["value"], user=request.user):
                updated.append(key)
        return success_response(
            data={"updated": updated},
            message=f"{len(updated)} setting(s) updated.",
        )


class PublicSettingsView(APIView):
    """GET public-safe settings (feature flags, institution profile)."""

    permission_classes = [AllowAny]

    def get(self, request):
        settings = PlatformSettings.public_settings()
        logo_setting = next(
            (setting for setting in settings if setting["key"] == "institution.logo"),
            None,
        )
        logo_file_id = (
            logo_setting["value"].get("file_id") if logo_setting else None
        )
        if logo_file_id:
            logo = File.objects.filter(
                pk=logo_file_id,
                status=FileStatus.READY,
                extension__in={"png", "jpg", "jpeg", "webp"},
                mime_type__in={"image/png", "image/jpeg", "image/webp"},
                size_bytes__lte=5 * 1024 * 1024,
            ).first()
            if logo:
                logo_setting["url"] = request.build_absolute_uri(
                    FileService.get_download_url(logo, expires_in=3600)
                )
        return success_response(
            data={
                "settings": settings,
                "nextAdmissionsUpdateAt": PlatformSettings.next_admissions_update_at(),
            }
        )
