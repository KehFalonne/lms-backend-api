"""Platform settings service — cached reads, admin writes, defaults registry."""

import logging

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
        return [
            {"key": key, "value": s["value"], "label": s["label"]}
            for key, s in PlatformSettings.all_settings().items()
            if s["isPublic"]
        ]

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
        PlatformSetting.objects.update_or_create(
            key=key,
            defaults={
                "category": spec["category"],
                "label": spec["label"],
                "description": spec["description"],
                "is_public": spec["is_public"],
                "value": value,
                "updated_by": user,
            },
        )
        cache.delete(CACHE_KEY)
        return True
