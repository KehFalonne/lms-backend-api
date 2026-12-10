from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.analytics.services.progress_service import ProgressService
from apps.common.feature_flags import FeatureEnabled
from apps.common.responses import error_response, success_response
from apps.analytics.models import (
    ContentProgress,
    LearningEvent,
    StudentCourseProgress,
)
from apps.content.models import ContentItem, CourseModule
from apps.courses.models import (
    CourseEnrollment,
    CourseInstructor,
    EnrollmentStatus,
)
from apps.courses.permissions import has_course_scope_permission


class ContentProgressView(APIView):
    """GET/PUT /api/v1/content/{content_id}/progress/"""

    serializer_class = None
    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.student_analytics")]

    def _item_for_student(self, request, content_id):
        item = get_object_or_404(ContentItem, pk=content_id, deleted_at__isnull=True)
        if not CourseEnrollment.objects.filter(
            student=request.user,
            course_offering_id=item.course_module.course_offering_id,
            status=EnrollmentStatus.ACTIVE,
        ).exists():
            return None
        return item

    def get(self, request, content_id):
        item = self._item_for_student(request, content_id)
        if item is None:
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )

        progress = ContentProgress.objects.filter(
            student=request.user, content_item=item
        ).first()
        return success_response(
            data={
                "status": progress.status if progress else "NOT_STARTED",
                "progressPercent": progress.progress_percent if progress else 0,
            }
        )

    @staticmethod
    def _embed_kind(item) -> str | None:
        """
        Classify an EMBED item's external URL: "media" (direct video/audio
        file), "document" (pdf/text preview), or "iframe" (hosted player
        like YouTube/Vimeo/Spotify that can't be progress-tracked).
        """
        import re

        full_url = (item.external_url or "").lower()
        # YouTube embeds with an extractable video ID are play-tracked via
        # the IFrame API on the frontend — treat like direct media.
        if re.search(
            r"youtube\.com/(embed|live|shorts)/[\w-]{6,}"
            r"|youtube\.com/watch\?[^#]*v=[\w-]{6,}"
            r"|youtu\.be/[\w-]{6,}",
            full_url,
        ):
            return "media"
        url = full_url.split("?")[0].split("#")[0]
        if re.search(r"\.(mp4|m4v|webm|ogg|mov)$", url):
            return "media"
        if re.search(r"\.(mp3|wav|m4a|aac|flac|opus|weba)$", url):
            return "media"
        if "freemusicarchive.org/track/" in url and "/stream" in url:
            return "media"
        if re.search(r"\.(pdf|txt|md)$", url):
            return "document"
        return "iframe"

    @classmethod
    def _completion_threshold(cls, item) -> int | None:
        """
        Minimum progress_percent required to mark an item COMPLETED.
        Mirrors the frontend gating in content-viewer.tsx — keep in sync.
        """
        content_type = item.content_type
        if content_type == "TEXT":
            return 90
        if content_type in ("VIDEO", "AUDIO"):
            return 90 if item.is_required else 50
        if content_type == "LINK":
            return 100
        if content_type == "EMBED":
            kind = cls._embed_kind(item)
            if kind == "media":
                return 90 if item.is_required else 50
            if kind == "iframe":
                # Hosted players (YouTube etc.) can't be tracked — require
                # the engagement percent the frontend accumulates from dwell.
                return 100
            return None
        if content_type == "PDF":
            # PDF viewers can't be introspected — require the dwell-based
            # engagement percent the frontend accumulates while the preview
            # is on screen.
            return 100
        return None

    def put(self, request, content_id):
        item = self._item_for_student(request, content_id)
        if item is None:
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )
        if (
            not item.is_published
            or not item.course_module.is_published
            or item.deleted_at is not None
        ):
            return error_response("Content is not available.", status_code=404)

        status_value = request.data.get("status")
        if status_value not in {"NOT_STARTED", "IN_PROGRESS", "COMPLETED"}:
            return error_response("Invalid progress status.", status_code=400)
        progress_percent = request.data.get("progressPercent")
        if progress_percent is None:
            progress_percent = request.data.get("progress_percent")
        if progress_percent is not None:
            try:
                progress_percent = int(progress_percent)
            except (TypeError, ValueError):
                return error_response(
                    "progressPercent must be a whole number.", status_code=400
                )
            if not 0 <= progress_percent <= 100:
                return error_response(
                    "progressPercent must be between 0 and 100.", status_code=400
                )
        if status_value == "COMPLETED":
            threshold = self._completion_threshold(item)
            if threshold is not None:
                effective = progress_percent
                if effective is None:
                    effective = (
                        ContentProgress.objects.filter(
                            student=request.user, content_item=item
                        )
                        .values_list("progress_percent", flat=True)
                        .first()
                        or 0
                    )
                if effective < threshold:
                    return error_response(
                        f"Reach {threshold}% of this lesson before marking it complete.",
                        status_code=400,
                    )
            if item.content_type == "TEXT":
                # Mirror the frontend: TEXT also requires real dwell time,
                # not just a deep scroll. Estimate ~200 wpm from the body.
                import re

                from django.utils import timezone

                existing = ContentProgress.objects.filter(
                    student=request.user, content_item=item
                ).first()
                if not existing or not existing.started_at:
                    return error_response(
                        "Open the lesson before marking it complete.",
                        status_code=400,
                    )
                text = re.sub(r"<[^>]+>", " ", item.body or "")
                words = len(text.split())
                estimated_seconds = max(30.0, (words / 200.0) * 60.0)
                wall_elapsed = (timezone.now() - existing.started_at).total_seconds()
                # Prefer heartbeat-accumulated visible time; fall back to
                # wall-clock for clients that don't send heartbeats.
                engaged = existing.engaged_seconds or 0
                elapsed = engaged if engaged > 0 else wall_elapsed
                if elapsed < estimated_seconds * 0.5:
                    return error_response(
                        "Spend more time with this lesson before marking it complete.",
                        status_code=400,
                    )
            # Iframe embeds and PDFs require minimum dwell before completion
            # (60s for embeds, 30s for PDFs) — mirrors the frontend timer.
            dwell_seconds = None
            if item.content_type == "PDF":
                dwell_seconds = 30
            elif item.content_type == "EMBED" and self._embed_kind(item) == "iframe":
                dwell_seconds = 60
            if dwell_seconds is not None:
                from django.utils import timezone

                existing = ContentProgress.objects.filter(
                    student=request.user, content_item=item
                ).first()
                if not existing or not existing.started_at:
                    return error_response(
                        "Open the content before marking it complete.",
                        status_code=400,
                    )
                wall_elapsed = (timezone.now() - existing.started_at).total_seconds()
                engaged = existing.engaged_seconds or 0
                elapsed = engaged if engaged > 0 else wall_elapsed
                if elapsed < dwell_seconds:
                    return error_response(
                        f"Spend at least {dwell_seconds} seconds with this content before marking it complete.",
                        status_code=400,
                    )

        cp = ProgressService.mark_content_progress(
            student=request.user,
            content_item=item,
            status=status_value,
            progress_percent=progress_percent,
        )

        # Fire-and-forget: recompute overall course progress
        try:
            ProgressService.recompute(
                student=request.user,
                course_offering_id=item.course_module.course_offering_id,
            )
        except Exception:
            pass

        return success_response(
            data={
                "id": str(cp.id),
                "status": cp.status,
                "progressPercent": cp.progress_percent,
            },
            message="Progress updated.",
        )


class ContentHeartbeatView(APIView):
    """
    POST /api/v1/content/{content_id}/progress/heartbeat/

    Accumulates visible-time seconds for a content item. The frontend pings
    every ~30s while the lesson is on screen; each call credits at most
    HEARTBEAT_MAX_SECONDS so a forged burst can't inflate engagement.
    """

    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.student_analytics")]
    HEARTBEAT_MAX_SECONDS = 120

    def post(self, request, content_id):
        item = ContentProgressView()._item_for_student(request, content_id)
        if item is None:
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )
        if item.deleted_at is not None:
            return error_response("Content is not available.", status_code=404)

        try:
            seconds = int(request.data.get("seconds", 30))
        except (TypeError, ValueError):
            seconds = 30
        seconds = max(0, min(seconds, self.HEARTBEAT_MAX_SECONDS))

        from django.utils import timezone

        cp, created = ContentProgress.objects.get_or_create(
            student=request.user,
            content_item=item,
            defaults={
                "status": "IN_PROGRESS",
                "started_at": timezone.now(),
            },
        )
        if cp.status == "COMPLETED":
            return success_response(
                data={
                    "engagedSeconds": cp.engaged_seconds,
                    "status": cp.status,
                }
            )
        update_fields = ["engaged_seconds", "last_accessed_at"]
        cp.engaged_seconds = (cp.engaged_seconds or 0) + seconds
        if not cp.started_at:
            cp.started_at = timezone.now()
            update_fields.append("started_at")
        if cp.status == "NOT_STARTED":
            cp.status = "IN_PROGRESS"
            update_fields.append("status")
        cp.save(update_fields=update_fields)
        return success_response(
            data={
                "engagedSeconds": cp.engaged_seconds,
                "status": cp.status,
            }
        )


class CourseProgressInsightsView(APIView):
    """
    GET /api/v1/course-offerings/{offering_id}/progress-insights/

    Lecturer/admin view: per-module completion breakdown, weakest module,
    and at-risk students (low completion, below pass mark, or inactive).
    """

    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request, offering_id):
        instructor = CourseInstructor.objects.filter(
            course_offering_id=offering_id,
            user=request.user,
        ).exists()
        is_global_admin = request.user.has_global_role(
            "SUPER_ADMIN", "UNIVERSITY_ADMIN"
        )
        has_permission = has_course_scope_permission(
            request.user, offering_id, "analytics.view"
        ) or (instructor and request.user.has_global_permission_code("analytics.view"))
        if not (is_global_admin or has_permission):
            return error_response(
                "You are not an instructor for this course.",
                status_code=403,
            )
        from apps.analytics.services.insights_service import InsightsService

        data = InsightsService.course_insights(
            course_offering_id=offering_id, viewer=request.user
        )
        return success_response(data=data)


class StudentCourseProgressDetailView(APIView):
    """
    GET /api/v1/course-offerings/{offering_id}/my-progress/

    Student-facing per-course progress dashboard: completion/mastery,
    monthly activity series, assessment score history, module breakdown.
    """

    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.student_analytics")]

    def get(self, request, offering_id):
        enrollment = CourseEnrollment.objects.filter(
            student=request.user,
            course_offering_id=offering_id,
            status__in=[EnrollmentStatus.ACTIVE, EnrollmentStatus.COMPLETED],
        ).first()
        if enrollment is None:
            return error_response("You are not enrolled in this course.", status_code=403)

        from apps.analytics.models import LearningEvent
        from apps.analytics.services.insights_service import InsightsService
        from apps.assessments.models import AssessmentAttempt
        from apps.content.models import ContentItem, CourseModule

        progress = StudentCourseProgress.objects.filter(
            student=request.user, course_offering_id=offering_id
        ).first()

        # Monthly activity — events + completions bucketed by month
        events = LearningEvent.objects.filter(
            student=request.user, course_offering_id=offering_id
        ).values_list("occurred_at", flat=True)
        completions = ContentProgress.objects.filter(
            student=request.user,
            content_item__course_module__course_offering_id=offering_id,
            completed_at__isnull=False,
        ).values_list("completed_at", flat=True)

        monthly: dict[str, dict] = {}
        for dt in events:
            if dt is not None:
                key = dt.strftime("%Y-%m")
                monthly.setdefault(key, {"month": key, "events": 0, "completions": 0})[
                    "events"
                ] += 1
        for dt in completions:
            if dt is not None:
                key = dt.strftime("%Y-%m")
                bucket = monthly.setdefault(
                    key, {"month": key, "events": 0, "completions": 0}
                )
                bucket["completions"] += 1
        monthly_series = [monthly[k] for k in sorted(monthly)][-12:]

        # Assessment score history (graded attempts only)
        attempts = (
            AssessmentAttempt.objects.filter(
                student=request.user,
                assessment__course_offering_id=offering_id,
                status__in=("GRADED", "AUTO_GRADED"),
                percentage__isnull=False,
            )
            .select_related("assessment")
            .order_by("submitted_at")
        )
        score_history = [
            {
                "assessmentId": str(a.assessment_id),
                "title": a.assessment.title,
                "percentage": float(a.percentage),
                "submittedAt": a.submitted_at.isoformat() if a.submitted_at else None,
            }
            for a in attempts
        ]

        # Module breakdown for this student
        modules = CourseModule.objects.filter(
            course_offering_id=offering_id, is_published=True
        ).order_by("position")
        module_breakdown = []
        for m in modules:
            items = ContentItem.objects.filter(
                course_module=m, is_published=True, deleted_at__isnull=True
            )
            total = items.count()
            done = ContentProgress.objects.filter(
                student=request.user,
                content_item__in=items,
                status="COMPLETED",
            ).count()
            module_breakdown.append(
                {
                    "moduleId": str(m.id),
                    "title": m.title,
                    "position": m.position,
                    "itemCount": total,
                    "completedCount": done,
                    "completionPercent": round(done / total * 100, 1) if total else 0,
                }
            )

        return success_response(
            data={
                "completionPercent": str(progress.progress_percentage) if progress else "0",
                "masteryPercentage": str(progress.mastery_percentage) if progress else "0",
                "assessmentAverage": (
                    str(progress.assessment_average)
                    if progress and progress.assessment_average is not None
                    else None
                ),
                "insights": InsightsService.student_insights(request.user),
                "monthlyActivity": monthly_series,
                "scoreHistory": score_history,
                "moduleBreakdown": module_breakdown,
            }
        )


class LecturerContentProgressView(APIView):
    """Read-only content engagement report for course instructors."""

    permission_classes = [IsAuthenticatedAndActive]

    def get(self, request, offering_id):
        instructor = CourseInstructor.objects.filter(
            course_offering_id=offering_id,
            user=request.user,
        ).exists()
        is_global_admin = request.user.has_global_role(
            "SUPER_ADMIN", "UNIVERSITY_ADMIN"
        )
        has_permission = has_course_scope_permission(
            request.user, offering_id, "analytics.view"
        ) or (instructor and request.user.has_global_permission_code("analytics.view"))
        if not (is_global_admin or has_permission):
            return error_response(
                "You are not an instructor for this course.",
                status_code=403,
            )

        modules = list(
            CourseModule.objects.filter(
                course_offering_id=offering_id,
                is_published=True,
            )
            .order_by("position", "created_at")
            .values("id", "title")
        )
        module_ids = [module["id"] for module in modules]
        items = list(
            ContentItem.objects.filter(
                course_module_id__in=module_ids,
                is_published=True,
                deleted_at__isnull=True,
            )
            .order_by("course_module__position", "position", "created_at")
            .values("id", "course_module_id", "title", "content_type", "is_required")
        )
        item_ids = [item["id"] for item in items]
        enrollments = list(
            CourseEnrollment.objects.filter(
                course_offering_id=offering_id,
                status=EnrollmentStatus.ACTIVE,
            )
            .select_related("student")
            .order_by("student__last_name", "student__first_name")
        )
        progress_map = {
            (progress.student_id, progress.content_item_id): progress
            for progress in ContentProgress.objects.filter(
                student_id__in=[enrollment.student_id for enrollment in enrollments],
                content_item_id__in=item_ids,
            )
        }
        event_map = {
            (event.student_id, event.entity_id, event.event_type)
            for event in LearningEvent.objects.filter(
                student_id__in=[enrollment.student_id for enrollment in enrollments],
                entity_id__in=item_ids,
                event_type__in=["CONTENT_VIEWED", "PDF_OPENED", "PDF_DOWNLOADED"],
            )
        }
        module_titles = {module["id"]: module["title"] for module in modules}

        rows = []
        for enrollment in enrollments:
            student = enrollment.student
            for item in items:
                progress = progress_map.get((student.id, item["id"]))
                rows.append(
                    {
                        "studentId": str(student.id),
                        "studentName": f"{student.first_name} {student.last_name}".strip(),
                        "studentNumber": student.university_id,
                        "moduleId": str(item["course_module_id"]),
                        "moduleTitle": module_titles[item["course_module_id"]],
                        "contentId": str(item["id"]),
                        "contentTitle": item["title"],
                        "contentType": item["content_type"],
                        "isRequired": item["is_required"],
                        "status": progress.status if progress else "NOT_STARTED",
                        "progressPercent": progress.progress_percent if progress else 0,
                        "startedAt": (
                            progress.started_at.isoformat()
                            if progress and progress.started_at
                            else None
                        ),
                        "completedAt": (
                            progress.completed_at.isoformat()
                            if progress and progress.completed_at
                            else None
                        ),
                        "lastAccessedAt": (
                            progress.last_accessed_at.isoformat() if progress else None
                        ),
                        "opened": (
                            (student.id, item["id"], "PDF_OPENED") in event_map
                            if item["content_type"] == "PDF"
                            else False
                        ),
                        "viewed": (student.id, item["id"], "CONTENT_VIEWED") in event_map,
                        "downloaded": (
                            (student.id, item["id"], "PDF_DOWNLOADED") in event_map
                            if item["content_type"] == "PDF"
                            else False
                        ),
                    }
                )

        return success_response(
            data={
                "modules": [
                    {"id": str(module["id"]), "title": module["title"]}
                    for module in modules
                ],
                "rows": rows,
                "academicGrading": {
                    "enabled": False,
                    "message": "Content completion is participation evidence only and does not create academic marks.",
                },
            }
        )
