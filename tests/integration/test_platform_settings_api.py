import copy
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import override_settings

from django.contrib.auth import get_user_model
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.files.models import File, FileStatus
from apps.files.services.file_service import FileService
from apps.university.models import PlatformSetting, SettingCategory
from apps.university.services.settings_service import PlatformSettings
from config.settings import base as base_settings

pytestmark = pytest.mark.django_db


def _dead_redis_cache():
    """The production default cache config, pointed at a closed port to simulate
    an unreachable Redis. Built from base.py so the IGNORE_EXCEPTIONS resilience
    setting under test is the real one, not a test-local copy."""
    config = copy.deepcopy(base_settings.CACHES["default"])
    config["LOCATION"] = "redis://127.0.0.1:6399/0"
    return config


def _dead_redis_cache_without_resilience():
    """Same dead-Redis cache but with connection errors re-raised (no
    IGNORE_EXCEPTIONS), used as a negative control to prove the regression test
    detects the original failure mode."""
    config = copy.deepcopy(base_settings.CACHES["default"])
    config["LOCATION"] = "redis://127.0.0.1:6399/0"
    config["OPTIONS"]["IGNORE_EXCEPTIONS"] = False
    return config


def test_staff_flag_alone_does_not_grant_platform_settings_access():
    staff_user = get_user_model().objects.create_user(
        email="settings-staff@x.y",
        university_id="GU-SETTINGS-STAFF",
        password="test-password",
        first_name="Settings",
        last_name="Staff",
        is_staff=True,
    )
    api = APIClient()
    api.force_authenticate(user=staff_user)

    assert api.get("/api/v1/settings/").status_code == 403
    assert api.patch(
        "/api/v1/settings/", {"settings": []}, format="json"
    ).status_code == 403


def test_public_settings_preserve_setting_keys_and_upload_limit():
    admin = get_user_model().objects.create_superuser(
        email="settings-admin@x.y",
        university_id="GU-SETTINGS-ADMIN",
        password="test-password",
        first_name="Settings",
        last_name="Admin",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    update_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {"key": "security.max_upload_mb", "value": {"mb": 100}},
                {"key": "feature.grade_appeals", "value": {"enabled": False}},
            ]
        },
        format="json",
    )
    assert update_response.status_code == 200
    assert update_response.json()["data"]["updated"] == [
        "security.max_upload_mb",
        "feature.grade_appeals",
    ]

    public_response = api.get("/api/v1/settings/public/")
    assert public_response.status_code == 200
    public_settings = public_response.json()["data"]["settings"]
    assert isinstance(public_settings, list)
    settings_by_key = {setting["key"]: setting for setting in public_settings}
    assert settings_by_key["security.max_upload_mb"]["value"] == {"mb": 100}
    assert settings_by_key["feature.grade_appeals"]["value"] == {"enabled": False}
    assert settings_by_key["institution.name"]["value"]["name"] == "GRACIOUS University"

    FileService.validate("large.pdf", 75 * 1024 * 1024)
    with pytest.raises(ValidationError, match="100 MB"):
        FileService.validate("too-large.pdf", 101 * 1024 * 1024)

    assert PlatformSetting.objects.get(key="security.max_upload_mb").value == {
        "mb": 100
    }

    anonymous_response = APIClient().get("/api/v1/settings/public/")
    assert anonymous_response.status_code == 200
    anonymous_keys = {
        setting["key"] for setting in anonymous_response.json()["data"]["settings"]
    }
    assert "institution.name" in anonymous_keys


def test_admissions_date_can_be_saved_from_json_encoded_request_body():
    admin = get_user_model().objects.create_superuser(
        email="admissions-settings-admin@x.y",
        university_id="GU-ADMISSIONS-SETTINGS-ADMIN",
        password="test-password",
        first_name="Admissions",
        last_name="Admin",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    payload = {
        "settings": [
            {
                "key": "website.admissions",
                "value": {"applicationOpensAt": "2027-09-01"},
            }
        ]
    }
    response = api.patch("/api/v1/settings/", payload, format="json")

    assert response.status_code == 200
    assert response.json()["data"]["updated"] == ["website.admissions"]
    assert PlatformSetting.objects.get(key="website.admissions").value == {
        "applicationOpensAt": "2027-09-01"
    }

    public_response = APIClient().get("/api/v1/settings/public/")
    public_admissions = next(
        setting["value"]
        for setting in public_response.json()["data"]["settings"]
        if setting["key"] == "website.admissions"
    )
    assert public_admissions["title"] == "Applications open soon"
    assert public_admissions["dates"] == [
        {"icon": "calendar", "label": "Opening date", "value": "1 September 2027"}
    ]

    encoded_response = api.patch(
        "/api/v1/settings/",
        json.dumps(json.dumps(payload)),
        content_type="application/json",
    )

    assert encoded_response.status_code == 200
    assert PlatformSetting.objects.get(key="website.admissions").value == {
        "applicationOpensAt": "2027-09-01"
    }


def test_unknown_settings_are_hidden_and_rejected_without_partial_updates():
    admin = get_user_model().objects.create_superuser(
        email="settings-legacy-admin@x.y",
        university_id="GU-SETTINGS-LEGACY",
        password="test-password",
        first_name="Settings",
        last_name="Admin",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    PlatformSetting.objects.create(
        key="feature.discussion_categories",
        category=SettingCategory.FEATURE,
        label="Discussion categories",
        value={"enabled": True},
        is_public=True,
    )
    PlatformSettings.set("security.max_upload_mb", {"mb": 75})

    settings_response = api.get("/api/v1/settings/")
    assert settings_response.status_code == 200
    settings = settings_response.json()["data"]["settings"]
    assert all(setting["key"] != "feature.discussion_categories" for setting in settings)

    update_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {"key": "security.max_upload_mb", "value": {"mb": 125}},
                {
                    "key": "feature.discussion_categories",
                    "value": {"enabled": False},
                },
            ]
        },
        format="json",
    )
    assert update_response.status_code == 400
    assert PlatformSettings.get("security.max_upload_mb") == {"mb": 75}

    invalid_value_response = api.patch(
        "/api/v1/settings/",
        {"settings": [{"key": "security.max_upload_mb", "value": {"mb": 0}}]},
        format="json",
    )
    assert invalid_value_response.status_code == 400
    assert PlatformSettings.get("security.max_upload_mb") == {"mb": 75}


def test_sidebar_brand_settings_are_editable_and_public():
    admin = get_user_model().objects.create_superuser(
        email="settings-brand-admin@x.y",
        university_id="GU-SETTINGS-BRAND",
        password="test-password",
        first_name="Brand",
        last_name="Admin",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    update_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {
                    "key": "institution.product_name",
                    "value": {"name": "Campus Portal"},
                },
                {
                    "key": "institution.session_label",
                    "value": {"label": "Protected workspace"},
                },
            ]
        },
        format="json",
    )

    assert update_response.status_code == 200
    settings_response = APIClient().get("/api/v1/settings/public/")
    public_settings = {
        setting["key"]: setting["value"]
        for setting in settings_response.json()["data"]["settings"]
    }
    assert public_settings["institution.product_name"] == {"name": "Campus Portal"}
    assert public_settings["institution.session_label"] == {
        "label": "Protected workspace"
    }

    too_long_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {
                    "key": "institution.product_name",
                    "value": {"name": "x" * 101},
                }
            ]
        },
        format="json",
    )
    assert too_long_response.status_code == 400


def test_institution_logo_requires_admin_uploaded_image_and_is_public():
    user_model = get_user_model()
    admin = user_model.objects.create_superuser(
        email="logo-admin@x.y",
        university_id="GU-LOGO-ADMIN",
        password="test-password",
        first_name="Logo",
        last_name="Admin",
    )
    other_admin = user_model.objects.create_superuser(
        email="logo-other-admin@x.y",
        university_id="GU-LOGO-OTHER",
        password="test-password",
        first_name="Other",
        last_name="Admin",
    )
    logo = File.objects.create(
        original_name="school-logo.png",
        storage_key="uploads/school-logo.png",
        mime_type="image/png",
        extension="png",
        size_bytes=1024,
        status=FileStatus.READY,
        uploaded_by=admin,
    )
    another_logo = File.objects.create(
        original_name="other-school-logo.png",
        storage_key="uploads/other-school-logo.png",
        mime_type="image/png",
        extension="png",
        size_bytes=1024,
        status=FileStatus.READY,
        uploaded_by=other_admin,
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    update_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {
                    "key": "institution.logo",
                    "value": {"fileId": str(logo.id)},
                }
            ]
        },
        format="json",
    )
    assert update_response.status_code == 200

    public_response = APIClient().get("/api/v1/settings/public/")
    public_logo = next(
        setting
        for setting in public_response.json()["data"]["settings"]
        if setting["key"] == "institution.logo"
    )
    assert public_logo["value"] == {"fileId": str(logo.id)}
    parsed_url = urlparse(public_logo["url"])
    assert parsed_url.path == "/api/v1/files/local-download/"
    assert parse_qs(parsed_url.query)["key"] == [logo.storage_key]
    assert parse_qs(parsed_url.query)["sig"]

    rejected_response = api.patch(
        "/api/v1/settings/",
        {
            "settings": [
                {
                    "key": "institution.logo",
                    "value": {"fileId": str(another_logo.id)},
                }
            ]
        },
        format="json",
    )
    assert rejected_response.status_code == 400


def test_settings_endpoints_survive_unreachable_redis():
    # Regression: an unreachable Redis must not 500 the settings endpoints.
    # The default cache ignores connection errors so reads fall back to the DB
    # and writes still persist (previously this returned HTTP 500).
    assert (
        base_settings.CACHES["default"]["OPTIONS"].get("IGNORE_EXCEPTIONS") is True
    ), "default cache must set IGNORE_EXCEPTIONS so Redis outages do not 500"

    admin = get_user_model().objects.create_superuser(
        email="redis-outage-admin@x.y",
        university_id="GU-REDIS-OUTAGE",
        password="test-password",
        first_name="Redis",
        last_name="Outage",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    patch_response = api.patch(
        "/api/v1/settings/",
        {"settings": [{"key": "security.max_upload_mb", "value": {"mb": 42}}]},
        format="json",
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["data"]["updated"] == ["security.max_upload_mb"]

    get_response = api.get("/api/v1/settings/")
    assert get_response.status_code == 200


@override_settings(CACHES={"default": _dead_redis_cache_without_resilience()})
def test_settings_endpoint_500s_without_cache_resilience():
    # Negative control: the same dead-Redis cache WITHOUT IGNORE_EXCEPTIONS
    # reproduces the original 500, proving the regression test is sensitive to
    # the resilience flag.
    admin = get_user_model().objects.create_superuser(
        email="no-resilience-admin@x.y",
        university_id="GU-NO-RESILIENCE",
        password="test-password",
        first_name="No",
        last_name="Resilience",
    )
    api = APIClient()
    api.force_authenticate(user=admin)

    response = api.patch(
        "/api/v1/settings/",
        {"settings": [{"key": "security.max_upload_mb", "value": {"mb": 43}}]},
        format="json",
    )
    assert response.status_code == 500


@override_settings(CACHES={"default": _dead_redis_cache_without_resilience()})
def test_error_detail_only_returned_when_requested():
    admin = get_user_model().objects.create_superuser(
        email="detail-admin@x.y",
        university_id="GU-DETAIL",
        password="test-password",
        first_name="Detail",
        last_name="Admin",
    )
    api = APIClient()
    api.force_authenticate(user=admin)
    payload = {"settings": [{"key": "security.max_upload_mb", "value": {"mb": 44}}]}

    generic = api.patch("/api/v1/settings/", payload, format="json")
    assert generic.status_code == 500
    assert "exception" not in generic.json()["errors"]

    detailed = api.patch(
        "/api/v1/settings/",
        payload,
        format="json",
        headers={"X-Error-Detail": "1"},
    )
    assert detailed.status_code == 500
    assert "ConnectionError" in detailed.json()["errors"]["exception"]


def test_set_writes_a_single_row_for_an_existing_key():
    admin = get_user_model().objects.create_superuser(
        email="settings-idempotent-admin@x.y",
        university_id="GU-SETTINGS-IDEMPOTENT",
        password="test-password",
        first_name="Settings",
        last_name="Idempotent",
    )

    assert PlatformSettings.set("security.max_upload_mb", {"mb": 64}, user=admin) is True
    assert PlatformSettings.set("security.max_upload_mb", {"mb": 80}, user=admin) is True

    rows = PlatformSetting.objects.filter(key="security.max_upload_mb")
    assert rows.count() == 1
    assert PlatformSettings.get("security.max_upload_mb") == {"mb": 80}
    assert rows.get().updated_by_id == admin.id


def test_set_tolerates_duplicate_rows_for_a_key(monkeypatch):
    admin = get_user_model().objects.create_superuser(
        email="settings-duplicate-admin@x.y",
        university_id="GU-SETTINGS-DUPLICATE",
        password="test-password",
        first_name="Settings",
        last_name="Duplicate",
    )
    PlatformSetting.objects.create(
        key="institution.name",
        category=SettingCategory.INSTITUTION,
        label="Institution name",
        description="Display name shown across the platform.",
        value={"name": "Old"},
        is_public=True,
    )

    real_queryset = PlatformSetting.objects.filter(key="institution.name")
    duplicate_queryset = MagicMock()

    def fake_update(**kwargs):
        real_queryset.update(**kwargs)
        return 2

    duplicate_queryset.update.side_effect = fake_update

    with monkeypatch.context() as patch:
        patch.setattr(
            PlatformSetting.objects, "filter", lambda **kwargs: duplicate_queryset
        )
        assert PlatformSettings.set("institution.name", {"name": "New"}, user=admin) is True

    duplicate_queryset.create.assert_not_called()
    assert PlatformSettings.get("institution.name") == {"name": "New"}
    assert PlatformSetting.objects.filter(key="institution.name").count() == 1
