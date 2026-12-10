"""Platform settings API — admin management + public flags."""

import uuid

from django.db import transaction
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
        updates = request.data.get("settings")
        if not isinstance(updates, list):
            return error_response("Expected {settings: [{key, value}]}", status_code=400)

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

        updated = []
        for item in updates:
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
        return success_response(data={"settings": settings})
