"""Platform settings service — cached reads, admin writes, defaults registry."""

import logging
from copy import deepcopy
from datetime import datetime, time

from django.db import IntegrityError
from django.utils import timezone
from django.utils.dateparse import parse_date

from django.core.cache import cache

logger = logging.getLogger(__name__)

CACHE_KEY = "platform_settings:all"
CACHE_TTL = 60

# Canonical defaults — seeds missing keys so the UI always has something to show.
DEFAULTS: dict[str, dict] = {
    # ── Feature flags (public) ──────────────────────────────────────
    "feature.discussions": {
        "category": "FEATURE",
        "label": "Course discussions",
        "description": "Allow students and lecturers to use course forums.",
        "value": {"enabled": True},
        "is_public": True,
    },
    "feature.peer_review": {
        "category": "FEATURE",
        "label": "Peer review",
        "description": "Master switch for assignment peer-review workflows.",
        "value": {"enabled": False},
        "is_public": True,
    },
    "feature.grade_appeals": {
        "category": "FEATURE",
        "label": "Grade appeals",
        "description": "Allow students to appeal graded assessments.",
        "value": {"enabled": True},
        "is_public": True,
    },
    "feature.proctoring": {
        "category": "FEATURE",
        "label": "Exam proctoring",
        "description": "Enable webcam/screen monitoring during assessments.",
        "value": {"enabled": True},
        "is_public": True,
    },
    "feature.announcements": {
        "category": "FEATURE",
        "label": "Announcements",
        "description": "Allow lecturers to post course announcements.",
        "value": {"enabled": True},
        "is_public": True,
    },
    "feature.student_analytics": {
        "category": "FEATURE",
        "label": "Student analytics",
        "description": "Show students their progress dashboards and insights.",
        "value": {"enabled": True},
        "is_public": True,
    },
    # ── Institution profile (public) ────────────────────────────────
    "institution.name": {
        "category": "INSTITUTION",
        "label": "Institution name",
        "description": "Display name shown across the platform.",
        "value": {"name": "GRACIOUS University"},
        "is_public": True,
    },
    "institution.product_name": {
        "category": "INSTITUTION",
        "label": "Platform name",
        "description": "Name shown in the sidebar and sign-in brand.",
        "value": {"name": "GU-LMS"},
        "is_public": True,
    },
    "institution.logo": {
        "category": "INSTITUTION",
        "label": "Institution logo",
        "description": "School logo shown in the platform brand. The graduation-cap mark is used when no logo is uploaded.",
        "value": {"file_id": ""},
        "is_public": True,
    },
    "institution.session_label": {
        "category": "INSTITUTION",
        "label": "Sidebar status label",
        "description": "Short heading shown beside the shield at the bottom of the sidebar.",
        "value": {"label": "Secured session"},
        "is_public": True,
    },
    "institution.contact_email": {
        "category": "INSTITUTION",
        "label": "Contact email",
        "description": "Support contact shown to users.",
        "value": {"email": ""},
        "is_public": True,
    },
    "institution.tagline": {
        "category": "INSTITUTION",
        "label": "Tagline",
        "description": "Short motto shown on login/dashboard.",
        "value": {"text": ""},
        "is_public": True,
    },
    # ── Website content (public) ────────────────────────────────────
    "website.admissions": {
        "category": "WEBSITE",
        "label": "Application opening date",
        "description": "Set the date applications open. The landing page message updates automatically.",
        "value": {"applicationOpensAt": ""},
        "is_public": True,
    },
    # ── Security & policies (private) ───────────────────────────────
    "security.session_timeout_minutes": {
        "category": "SECURITY",
        "label": "Session timeout (minutes)",
        "description": "Idle minutes before a session expires.",
        "value": {"minutes": 480},
        "is_public": False,
    },
    "security.max_upload_mb": {
        "category": "SECURITY",
        "label": "Max upload size (MB)",
        "description": "Largest single file students/lecturers may upload.",
        "value": {"mb": 50},
        "is_public": True,
    },
}


class PlatformSettings:
    @staticmethod
    def _ensure_seeded():
        from apps.university.models import PlatformSetting

        existing = set(PlatformSetting.objects.values_list("key", flat=True))
        missing = [
            PlatformSetting(
                key=key,
                category=spec["category"],
                label=spec["label"],
                description=spec["description"],
                value=spec["value"],
                is_public=spec["is_public"],
            )
            for key, spec in DEFAULTS.items()
            if key not in existing
        ]
        if missing:
            PlatformSetting.objects.bulk_create(missing, ignore_conflicts=True)

    @staticmethod
    def all_settings() -> dict[str, dict]:
        """Return {key: setting-dict} for admin views, seeding defaults lazily."""
        cached = cache.get(CACHE_KEY)
        if cached is not None:
            return cached
        PlatformSettings._ensure_seeded()
        from apps.university.models import PlatformSetting

        result = {
            s.key: {
                "key": s.key,
                "category": s.category,
                "label": s.label,
                "description": s.description,
                "value": s.value,
                "isPublic": s.is_public,
                "updatedAt": s.updated_at.isoformat(),
            }
            for s in PlatformSetting.objects.filter(key__in=DEFAULTS)
        }
        cache.set(CACHE_KEY, result, CACHE_TTL)
        return result

    @staticmethod
    def public_settings() -> list[dict]:
        """Public-safe subset for non-admin clients."""
        settings = []
        now = timezone.now()
        for key, setting in PlatformSettings.all_settings().items():
            if not setting["isPublic"]:
                continue

            value = deepcopy(setting["value"])
            if key == "website.admissions" and isinstance(value, dict):
                value = PlatformSettings._public_admissions_content(value, now)

            settings.append({"key": key, "value": value, "label": setting["label"]})
        return settings

    @staticmethod
    def next_admissions_update_at():
        """Return when a future application date changes the landing-page message."""
        now = timezone.now()
        admissions = PlatformSettings.all_settings().get("website.admissions", {})
        value = admissions.get("value", {})
        opening_date = value.get("applicationOpensAt") if isinstance(value, dict) else None
        if not isinstance(opening_date, str) or not opening_date:
            return None
        parsed_date = parse_date(opening_date)
        if parsed_date is None or parsed_date <= timezone.localdate(now):
            return None
        boundary = timezone.make_aware(datetime.combine(parsed_date, time.min))
        return boundary.isoformat()

    @staticmethod
    def _public_admissions_content(value: dict, now) -> dict:
        """Generate landing-page admissions copy from the one admin date field."""
        raw_date = value.get("applicationOpensAt")
        opening_date = parse_date(raw_date) if isinstance(raw_date, str) and raw_date else None
        today = timezone.localdate(now)
        formatted_date = (
            f"{opening_date.day} {opening_date.strftime('%B %Y')}"
            if opening_date
            else None
        )

        if opening_date is None:
            title = "Admissions opening date coming soon"
            description = "The application opening date will be announced here. Please check back for updates."
            empty_text = "The next application opening date will be announced soon."
            dates = []
            steps = [
                {
                    "title": "Get ready to apply",
                    "description": "Explore available programmes and check back here for the application opening date.",
                }
            ]
        elif opening_date > today:
            title = "Applications open soon"
            description = "Applications for the next intake are scheduled to open on the date below."
            empty_text = "Applications have not opened yet."
            dates = [{"icon": "calendar", "label": "Opening date", "value": formatted_date}]
            steps = [
                {
                    "title": "Prepare for applications",
                    "description": "Review available programmes and prepare your supporting documents before applications open.",
                }
            ]
        else:
            title = "Applications are now open"
            description = "We are accepting applications. Contact admissions for help with programmes and entry requirements."
            empty_text = "Applications are now open. Contact admissions for application information."
            dates = [
                {
                    "icon": "calendar",
                    "label": "Application status",
                    "value": f"Open now · since {formatted_date}",
                }
            ]
            steps = [
                {
                    "title": "Start your application",
                    "description": "Contact admissions for the application form, programme choices, and entry requirements.",
                }
            ]

        return {
            "eyebrow": "Admissions",
            "title": title,
            "description": description,
            "emptyText": empty_text,
            "dates": dates,
            "steps": steps,
            "primaryLabel": "Contact admissions",
            "secondaryLabel": "Read FAQs",
        }

    @staticmethod
    def get(key: str, default=None):
        s = PlatformSettings.all_settings().get(key)
        return s["value"] if s else default

    @staticmethod
    def is_enabled(key: str) -> bool:
        v = PlatformSettings.get(key, {})
        return bool(v.get("enabled", False)) if isinstance(v, dict) else bool(v)

    @staticmethod
    def set(key: str, value: dict, user=None) -> bool:
        from apps.university.models import PlatformSetting

        spec = DEFAULTS.get(key)
        if spec is None:
            logger.warning("Unknown platform setting key: %s", key)
            return False
        fields = {
            "category": spec["category"],
            "label": spec["label"],
            "description": spec["description"],
            "is_public": spec["is_public"],
            "value": value,
        }

        updated = PlatformSetting.objects.filter(key=key).update(
            **fields,
            updated_by_id=user.pk if user is not None else None,
            updated_at=timezone.now(),
        )
        if updated == 0:
            try:
                PlatformSetting.objects.create(key=key, updated_by=user, **fields)
            except IntegrityError:
                updated = PlatformSetting.objects.filter(key=key).update(
                    **fields,
                    updated_by_id=user.pk if user is not None else None,
                    updated_at=timezone.now(),
                )
                if updated == 0:
                    logger.exception("Failed to persist platform setting %s", key)
                    return False
        cache.delete(CACHE_KEY)
        return True
