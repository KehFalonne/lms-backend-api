import logging
from datetime import date

from django.db import transaction
from django.utils import timezone

from apps.academics.models import (
    AcademicYear,
    AcademicYearStatus,
    Semester,
    SemesterStatus,
)

logger = logging.getLogger(__name__)


def _status_for_dates(
    start_date: date,
    end_date: date,
    today: date,
    *,
    upcoming_status: str,
    active_status: str,
    completed_status: str,
) -> str:
    if end_date < today:
        return completed_status
    if start_date > today:
        return upcoming_status
    return active_status


@transaction.atomic
def sync_current_academic_period(today: date | None = None) -> dict[str, str]:
    today = today or timezone.localdate()
    years = list(AcademicYear.objects.select_for_update().order_by("pk"))
    semesters = list(Semester.objects.select_for_update().order_by("pk"))

    matching_years = [year for year in years if year.start_date <= today <= year.end_date]
    if len(matching_years) != 1:
        return _skip_sync(
            today,
            f"expected one academic year for the date, found {len(matching_years)}",
        )

    year = matching_years[0]
    if year.status == AcademicYearStatus.ARCHIVED:
        return _skip_sync(today, f"academic year {year.name} is archived")

    matching_semesters = [
        semester
        for semester in semesters
        if semester.start_date <= today <= semester.end_date
    ]
    if len(matching_semesters) != 1:
        return _skip_sync(
            today,
            f"expected one semester for the date, found {len(matching_semesters)}",
        )

    semester = matching_semesters[0]
    if semester.academic_year_id != year.id:
        return _skip_sync(
            today, "the current semester does not belong to the current academic year"
        )
    if semester.status == SemesterStatus.ARCHIVED:
        return _skip_sync(today, f"semester {semester.name} is archived")
    if semester.start_date < year.start_date or semester.end_date > year.end_date:
        return _skip_sync(
            today, f"semester {semester.name} falls outside its academic year"
        )

    changed = False
    for candidate in years:
        is_current = candidate.id == year.id
        if candidate.status == AcademicYearStatus.ARCHIVED:
            next_status = candidate.status
        else:
            next_status = _status_for_dates(
                candidate.start_date,
                candidate.end_date,
                today,
                upcoming_status=AcademicYearStatus.UPCOMING,
                active_status=AcademicYearStatus.ACTIVE,
                completed_status=AcademicYearStatus.COMPLETED,
            )
        if candidate.is_current != is_current or candidate.status != next_status:
            candidate.is_current = is_current
            candidate.status = next_status
            candidate.save(update_fields=["is_current", "status", "updated_at"])
            changed = True

    for candidate in semesters:
        is_current = candidate.id == semester.id
        if candidate.status == SemesterStatus.ARCHIVED:
            next_status = candidate.status
        else:
            next_status = _status_for_dates(
                candidate.start_date,
                candidate.end_date,
                today,
                upcoming_status=SemesterStatus.UPCOMING,
                active_status=SemesterStatus.ACTIVE,
                completed_status=SemesterStatus.COMPLETED,
            )
        if candidate.is_current != is_current or candidate.status != next_status:
            candidate.is_current = is_current
            candidate.status = next_status
            candidate.save(update_fields=["is_current", "status", "updated_at"])
            changed = True

    return {
        "status": "updated" if changed else "unchanged",
        "date": today.isoformat(),
        "academic_year": year.name,
        "semester": semester.name,
    }


def _skip_sync(today: date, reason: str) -> dict[str, str]:
    logger.error("Academic period sync skipped for %s: %s", today, reason)
    return {"status": "skipped", "date": today.isoformat(), "reason": reason}
