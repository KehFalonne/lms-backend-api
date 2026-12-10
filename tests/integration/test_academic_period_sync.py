from datetime import date

import pytest

from apps.academics.models import (
    AcademicYear,
    AcademicYearStatus,
    Semester,
    SemesterStatus,
)
from apps.academics.services.academic_period_service import (
    sync_current_academic_period,
)

pytestmark = pytest.mark.django_db


def make_year(
    name, start, end, *, status=AcademicYearStatus.UPCOMING, current=False
):
    return AcademicYear.objects.create(
        name=name,
        start_date=start,
        end_date=end,
        status=status,
        is_current=current,
    )


def make_semester(
    year,
    name,
    code,
    sequence,
    start,
    end,
    *,
    status=SemesterStatus.UPCOMING,
    current=False,
):
    return Semester.objects.create(
        academic_year=year,
        name=name,
        code=code,
        sequence=sequence,
        start_date=start,
        end_date=end,
        status=status,
        is_current=current,
    )


def test_sync_moves_current_period_and_preserves_history():
    old_year = make_year(
        "2025/2026",
        date(2025, 9, 1),
        date(2026, 7, 31),
        status=AcademicYearStatus.ACTIVE,
        current=True,
    )
    old_semester = make_semester(
        old_year,
        "Semester 2",
        "S2",
        2,
        date(2026, 2, 1),
        date(2026, 7, 31),
        status=SemesterStatus.ACTIVE,
        current=True,
    )
    new_year = make_year("2026/2027", date(2026, 9, 1), date(2027, 7, 31))
    new_semester = make_semester(
        new_year, "Semester 1", "S1", 1, date(2026, 9, 1), date(2027, 1, 31)
    )
    second_semester = make_semester(
        new_year, "Semester 2", "S2", 2, date(2027, 2, 1), date(2027, 7, 31)
    )

    result = sync_current_academic_period(date(2026, 9, 15))
    repeated_result = sync_current_academic_period(date(2026, 9, 15))

    old_year.refresh_from_db()
    old_semester.refresh_from_db()
    new_year.refresh_from_db()
    new_semester.refresh_from_db()
    second_semester.refresh_from_db()
    assert result["status"] == "updated"
    assert repeated_result["status"] == "unchanged"
    assert (old_year.is_current, old_year.status) == (False, AcademicYearStatus.COMPLETED)
    assert (old_semester.is_current, old_semester.status) == (False, SemesterStatus.COMPLETED)
    assert (new_year.is_current, new_year.status) == (True, AcademicYearStatus.ACTIVE)
    assert (new_semester.is_current, new_semester.status) == (True, SemesterStatus.ACTIVE)
    assert (second_semester.is_current, second_semester.status) == (False, SemesterStatus.UPCOMING)
    assert AcademicYear.objects.count() == 2
    assert Semester.objects.count() == 3


def test_sync_does_not_change_flags_when_year_dates_overlap():
    current_year = make_year(
        "2026/2027",
        date(2026, 9, 1),
        date(2027, 7, 31),
        status=AcademicYearStatus.ACTIVE,
        current=True,
    )
    current_semester = make_semester(
        current_year,
        "Semester 1",
        "S1",
        1,
        date(2026, 9, 1),
        date(2027, 1, 31),
        status=SemesterStatus.ACTIVE,
        current=True,
    )
    make_year("2027/2028", date(2026, 10, 1), date(2027, 9, 30))

    result = sync_current_academic_period(date(2026, 10, 15))

    current_year.refresh_from_db()
    current_semester.refresh_from_db()
    assert result["status"] == "skipped"
    assert current_year.is_current is True
    assert current_semester.is_current is True


def test_sync_does_not_change_flags_when_no_year_matches_date():
    current_year = make_year(
        "2025/2026",
        date(2025, 9, 1),
        date(2026, 7, 31),
        status=AcademicYearStatus.ACTIVE,
        current=True,
    )
    current_semester = make_semester(
        current_year,
        "Semester 2",
        "S2",
        2,
        date(2026, 2, 1),
        date(2026, 7, 31),
        status=SemesterStatus.ACTIVE,
        current=True,
    )

    result = sync_current_academic_period(date(2026, 8, 15))

    current_year.refresh_from_db()
    current_semester.refresh_from_db()
    assert result["status"] == "skipped"
    assert current_year.is_current is True
    assert current_semester.is_current is True


def test_sync_does_not_change_flags_when_semester_dates_are_ambiguous():
    year = make_year(
        "2026/2027",
        date(2026, 9, 1),
        date(2027, 7, 31),
        status=AcademicYearStatus.ACTIVE,
        current=True,
    )
    current_semester = make_semester(
        year,
        "Semester 1",
        "S1",
        1,
        date(2026, 9, 1),
        date(2027, 1, 31),
        status=SemesterStatus.ACTIVE,
        current=True,
    )
    make_semester(
        year, "Special Semester", "S3", 3, date(2026, 10, 1), date(2026, 10, 31)
    )

    result = sync_current_academic_period(date(2026, 10, 15))

    year.refresh_from_db()
    current_semester.refresh_from_db()
    assert result["status"] == "skipped"
    assert year.is_current is True
    assert current_semester.is_current is True


def test_sync_does_not_change_flags_when_no_semester_matches_date():
    year = make_year(
        "2026/2027",
        date(2026, 9, 1),
        date(2027, 7, 31),
        status=AcademicYearStatus.ACTIVE,
        current=True,
    )
    current_semester = make_semester(
        year,
        "Semester 1",
        "S1",
        1,
        date(2026, 9, 1),
        date(2027, 1, 31),
        status=SemesterStatus.ACTIVE,
        current=True,
    )
    make_semester(year, "Semester 2", "S2", 2, date(2027, 3, 1), date(2027, 7, 31))

    result = sync_current_academic_period(date(2027, 2, 15))

    year.refresh_from_db()
    current_semester.refresh_from_db()
    assert result["status"] == "skipped"
    assert year.is_current is True
    assert current_semester.is_current is True
