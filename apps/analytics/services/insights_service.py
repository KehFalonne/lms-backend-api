"""
Derived learning signals: streaks, engagement totals, at-risk detection,
and per-module course breakdowns.

Rules-based by design — no ML. Everything here is explainable to a student
or lecturer in one sentence.
"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone

from apps.analytics.models import ContentProgress, LearningEvent, StudentCourseProgress
from apps.assessments.models import AssessmentAttempt
from apps.content.models import ContentItem, CourseModule
from apps.courses.models import CourseEnrollment, EnrollmentStatus


class InsightsService:
    # ── Student-facing ──────────────────────────────────────────────

    @staticmethod
    def learning_streak(user) -> int:
        """Consecutive days (ending today or yesterday) with any activity."""
        days = set()
        for dt in LearningEvent.objects.filter(student=user).values_list(
            "occurred_at", flat=True
        )[:5000]:
            days.add(dt.date())
        for dt in ContentProgress.objects.filter(student=user).values_list(
            "last_accessed_at", flat=True
        ):
            if dt:
                days.add(dt.date())
        if not days:
            return 0
        today = timezone.now().date()
        streak = 0
        cursor = today if today in days else today - timedelta(days=1)
        while cursor in days:
            streak += 1
            cursor -= timedelta(days=1)
        return streak

    @staticmethod
    def engaged_seconds_since(user, since) -> int:
        return (
            ContentProgress.objects.filter(
                student=user, last_accessed_at__gte=since
            ).aggregate(total=Sum("engaged_seconds"))["total"]
            or 0
        )

    @staticmethod
    def student_insights(user) -> dict:
        week_ago = timezone.now() - timedelta(days=7)
        return {
            "currentStreakDays": InsightsService.learning_streak(user),
            "engagedSeconds7d": InsightsService.engaged_seconds_since(user, week_ago),
        }

    # ── Lecturer-facing: course insights ────────────────────────────

    @staticmethod
    def course_insights(*, course_offering_id, viewer) -> dict | None:
        """
        Module-level completion breakdown + at-risk student list.
        Caller must already have verified instructor/admin permission.
        """
        modules = list(
            CourseModule.objects.filter(
                course_offering_id=course_offering_id,
                is_published=True,
            ).order_by("position")
        )
        module_ids = [m.id for m in modules]
        items = list(
            ContentItem.objects.filter(
                course_module_id__in=module_ids,
                is_published=True,
                deleted_at__isnull=True,
            )
        )
        item_ids = [i.id for i in items]

        # Completion counts per module
        completed_counts = dict(
            ContentProgress.objects.filter(
                content_item_id__in=item_ids, status="COMPLETED"
            )
            .values("content_item__course_module_id")
            .annotate(n=Count("id"))
            .values_list("content_item__course_module_id", "n")
        )
        started_counts = dict(
            ContentProgress.objects.filter(content_item_id__in=item_ids)
            .exclude(status="NOT_STARTED")
            .values("content_item__course_module_id")
            .annotate(n=Count("id"))
            .values_list("content_item__course_module_id", "n")
        )

        module_breakdown = []
        for m in modules:
            m_items = [i for i in items if i.course_module_id == m.id]
            done = sum(
                completed_counts.get(i.id, 0) for i in m_items
            )
            started = sum(started_counts.get(i.id, 0) for i in m_items)
            total = len(m_items)
            module_breakdown.append(
                {
                    "moduleId": str(m.id),
                    "title": m.title,
                    "position": m.position,
                    "itemCount": total,
                    "completedCount": done,
                    "completionPercent": round(done / total * 100, 1) if total else 0,
                    "startedCount": started,
                }
            )

        # At-risk students: enrolled, low completion or no recent activity
        week_ago = timezone.now() - timedelta(days=7)
        enrollments = list(
            CourseEnrollment.objects.filter(
                course_offering_id=course_offering_id,
                status=EnrollmentStatus.ACTIVE,
            ).select_related("student")
        )
        student_ids = [e.student_id for e in enrollments]

        progress_map = {
            p.student_id: p
            for p in StudentCourseProgress.objects.filter(
                student_id__in=student_ids,
                course_offering_id=course_offering_id,
            )
        }
        last_activity = dict(
            ContentProgress.objects.filter(student_id__in=student_ids)
            .values("student_id")
            .annotate(last=Avg("last_accessed_at"))
            .values_list("student_id", "last")
        )
        assessment_avg = dict(
            AssessmentAttempt.objects.filter(
                student_id__in=student_ids,
                assessment__course_offering_id=course_offering_id,
                status__in=("GRADED", "AUTO_GRADED"),
                percentage__isnull=False,
            )
            .values("student_id")
            .annotate(avg=Avg("percentage"))
            .values_list("student_id", "avg")
        )

        at_risk = []
        for e in enrollments:
            p = progress_map.get(e.student_id)
            completion = float(p.progress_percentage) if p else 0.0
            avg = assessment_avg.get(e.student_id)
            avg_f = float(avg) if avg is not None else None
            last_seen = last_activity.get(e.student_id)
            reasons = []
            if completion < 30:
                reasons.append("LOW_COMPLETION")
            if avg_f is not None and avg_f < 50:
                reasons.append("BELOW_PASS_MARK")
            if last_seen is None or last_seen < week_ago:
                reasons.append("NO_RECENT_ACTIVITY")
            if reasons:
                at_risk.append(
                    {
                        "studentId": str(e.student_id),
                        "name": f"{e.student.first_name} {e.student.last_name}".strip()
                        or e.student.username,
                        "universityId": getattr(e.student, "university_id", "") or "",
                        "completionPercent": round(completion, 1),
                        "assessmentAverage": round(avg_f, 1) if avg_f is not None else None,
                        "lastActivityAt": last_seen.isoformat() if last_seen else None,
                        "reasons": reasons,
                    }
                )

        at_risk.sort(key=lambda s: s["completionPercent"])
        weakest = min(module_breakdown, key=lambda m: m["completionPercent"], default=None)

        return {
            "moduleBreakdown": module_breakdown,
            "atRiskStudents": at_risk,
            "weakestModule": weakest,
            "enrolledCount": len(enrollments),
        }
