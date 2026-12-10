import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from celery.app.task import Task as CeleryBaseTask
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.academics.models import AcademicYear, AcademicYearStatus, Semester
from apps.accounts.models import (
    Permission,
    Role,
    RolePermission,
    UserRole,
)
from apps.accounts.services.rbac_service import RBACService
from apps.assessments.models import (
    Assessment,
    AssessmentAttempt,
    Question,
    QuestionBank,
    QuestionOption,
    QuestionType,
)
from apps.audit.models import AuditLog
from apps.audit.services.audit_service import AuditService
from apps.audit.services.retention_service import purge_audit_logs
from apps.common.audit_context import (
    apply_audit_context,
    capture_audit_context,
    get_audit_actor,
    get_audit_request,
    reset_audit_context,
    set_audit_context,
)
from apps.courses.models import Course, CourseOffering
from apps.files.models import File
from apps.university.models import Department, Faculty, Programme
from config.celery import AuditAwareTask, app as celery_app

User = get_user_model()
pytestmark = pytest.mark.django_db


@celery_app.task(name="test-audit-context-e2e")
def _audited_e2e_task():
    faculty = Faculty.objects.create(code="FCE", name="F Celery")
    department = Department.objects.create(faculty=faculty, code="DCE", name="D Celery")
    Course.objects.create(
        department=department, code="CCE", title="T Celery", credits=3, level=100
    )


@celery_app.task(name="test-audit-context-probe")
def _audited_probe_task(*args, **kwargs):
    request = get_audit_request()
    return get_audit_actor(), (request.id if request is not None else None)

LIST_URL = "/api/v1/audit-logs/"
FACETS_URL = "/api/v1/audit-logs/facets/"


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def superuser():
    return User.objects.create_superuser(
        email="root@x.y",
        university_id="GU0001",
        password="p",
        first_name="Root",
        last_name="Admin",
    )


@pytest.fixture
def student():
    return User.objects.create_user(
        email="s@x.y",
        university_id="GU2026001",
        password="p",
        first_name="Sam",
        last_name="Student",
        status="ACTIVE",
    )


@pytest.fixture
def auditor(student):
    """A regular user granted the audit.view permission via a GLOBAL role."""
    perm = Permission.objects.create(
        code="audit.view", name="View audit logs", module="audit"
    )
    role = Role.objects.create(code="AUDITOR", name="Auditor", is_system_role=True)
    RolePermission.objects.create(role=role, permission=perm)
    UserRole.objects.create(user=student, role=role)
    return student


class TestAuditLogListPermissions:
    def test_anonymous_rejected(self, api):
        assert api.get(LIST_URL).status_code in (401, 403)

    def test_user_without_permission_rejected(self, api, student):
        api.force_authenticate(user=student)
        assert api.get(LIST_URL).status_code == 403

    def test_superuser_allowed(self, api, superuser):
        api.force_authenticate(user=superuser)
        assert api.get(LIST_URL).status_code == 200

    def test_permission_holder_allowed(self, api, auditor):
        api.force_authenticate(user=auditor)
        res = api.get(LIST_URL)
        assert res.status_code == 200
        assert res.json()["success"] is True


class TestAuditLogListFilters:
    @pytest.fixture
    def logs(self, superuser):
        AuditService.record(
            action="USER_CREATED",
            entity_type="User",
            entity_id=superuser.id,
            new_values={"email": "a@b.c"},
        )
        AuditService.record(
            action="GRADE_PUBLISHED",
            entity_type="Grade",
            new_values={"score": "88.5"},
        )
        AuditService.record(
            action="USER_DELETED",
            entity_type="User",
            old_values={"email": "old@b.c"},
        )

    def test_filter_by_action(self, api, superuser, logs):
        api.force_authenticate(user=superuser)
        res = api.get(LIST_URL, {"action": "GRADE"})
        data = res.json()["data"]
        assert res.status_code == 200
        assert len(data) == 1
        assert data[0]["action"] == "GRADE_PUBLISHED"

    def test_entity_type_is_case_insensitive(self, api, superuser, logs):
        api.force_authenticate(user=superuser)
        res = api.get(LIST_URL, {"entityType": "grade"})
        data = res.json()["data"]
        assert len(data) == 1
        assert data[0]["entityType"] == "Grade"

    def test_filter_by_actor(self, api, superuser, logs):
        AuditService.record(
            action="AUTH_LOGIN",
            actor=superuser,
            entity_type="User",
            entity_id=superuser.id,
        )
        api.force_authenticate(user=superuser)
        res = api.get(LIST_URL, {"actor": "GU0001"})
        assert all(
            log["actor"] and log["actor"]["universityId"] == "GU0001"
            for log in res.json()["data"]
        )

    def test_date_range_filter(self, api, superuser):
        AuditService.record(action="TEST_OLD", entity_type="X")
        api.force_authenticate(user=superuser)
        res = api.get(
            LIST_URL,
            {"createdFrom": "2999-01-01", "createdTo": "2999-12-31"},
        )
        assert res.json()["data"] == []
        assert res.json()["meta"]["total"] == 0

    def test_invalid_date_rejected(self, api, superuser):
        api.force_authenticate(user=superuser)
        res = api.get(LIST_URL, {"createdFrom": "not-a-date"})
        assert res.status_code == 400

    def test_pagination_meta(self, api, superuser):
        for i in range(5):
            AuditService.record(action=f"BULK_{i}", entity_type="X")
        api.force_authenticate(user=superuser)
        res = api.get(LIST_URL, {"page": 1, "pageSize": 2})
        body = res.json()
        assert len(body["data"]) == 2
        assert body["meta"]["total"] >= 5
        assert body["meta"]["totalPages"] >= 3


class TestAuditLogFacets:
    def test_facets_require_permission(self, api, student):
        api.force_authenticate(user=student)
        assert api.get(FACETS_URL).status_code == 403

    def test_facets_return_distinct_values(self, api, superuser):
        AuditService.record(action="AAA_ONE", entity_type="Foo")
        AuditService.record(action="AAA_ONE", entity_type="Bar")
        AuditService.record(action="BBB_TWO", entity_type="Foo")
        api.force_authenticate(user=superuser)
        res = api.get(FACETS_URL)
        assert res.status_code == 200
        data = res.json()["data"]
        assert "AAA_ONE" in data["actions"]
        assert "BBB_TWO" in data["actions"]
        assert "Foo" in data["entityTypes"]
        assert "Bar" in data["entityTypes"]


class TestAuditLogImmutability:
    def test_update_blocked(self):
        log = AuditService.record(action="X", entity_type="Y")
        log.action = "HACKED"
        with pytest.raises(ValidationError):
            log.save()

    def test_delete_blocked(self):
        log = AuditService.record(action="X", entity_type="Y")
        with pytest.raises(ValidationError):
            log.delete()


class TestAuditServiceRedaction:
    def test_sensitive_keys_redacted(self):
        log = AuditService.record(
            action="TEST",
            entity_type="X",
            new_values={
                "email": "a@b.c",
                "password": "hunter2",
                "nested": {"api_key": "sekret", "ok": 1},
                "items": [{"token": "abc", "v": 2}],
            },
            metadata={"authorization": "Bearer x", "note": "hi"},
        )
        assert log is not None
        assert log.new_values["email"] == "a@b.c"
        assert log.new_values["password"] == "***REDACTED***"
        assert log.new_values["nested"]["api_key"] == "***REDACTED***"
        assert log.new_values["nested"]["ok"] == 1
        assert log.new_values["items"][0]["token"] == "***REDACTED***"
        assert log.metadata["authorization"] == "***REDACTED***"
        assert log.metadata["note"] == "hi"


class TestAuditSignals:
    def test_user_create_is_audited(self):
        before = AuditLog.objects.filter(action="USER_CREATED").count()
        User.objects.create_user(
            email="new@x.y",
            university_id="GU9",
            password="p",
            first_name="N",
            last_name="U",
        )
        assert (
            AuditLog.objects.filter(action="USER_CREATED").count() == before + 1
        )

    def test_user_update_diffs_old_and_new(self):
        user = User.objects.create_user(
            email="chg@x.y",
            university_id="GU10",
            password="p",
            first_name="C",
            last_name="U",
        )
        user.status = "SUSPENDED"
        user.save(update_fields=["status", "updated_at"])
        log = AuditLog.objects.filter(
            action="USER_UPDATED", entity_id=user.id
        ).latest("created_at")
        assert log.old_values["status"] == "ACTIVE" or log.old_values[
            "status"
        ] in ("PENDING", "ACTIVE")
        assert log.new_values["status"] == "SUSPENDED"

    def test_skip_flag_suppresses_signal(self):
        from apps.academics.models import AcademicYear

        import datetime

        year = AcademicYear.objects.create(
            name="2099-2100",
            start_date=datetime.date(2099, 9, 1),
            end_date=datetime.date(2100, 6, 30),
        )
        year._skip_audit_log = True
        year.status = "ACTIVE"
        year.save(update_fields=["status", "updated_at"])
        assert not AuditLog.objects.filter(
            action="ACADEMIC_YEAR_UPDATED", entity_id=year.id
        ).exists()

    def test_generic_crud_coverage(self):
        from apps.courses.models import Course
        from apps.university.models import Department, Faculty

        faculty = Faculty.objects.create(code="TST", name="Test Faculty")
        assert AuditLog.objects.filter(
            action="FACULTY_CREATED", entity_id=faculty.id
        ).exists()

        department = Department.objects.create(
            faculty=faculty, code="TST", name="Test Dept"
        )
        assert AuditLog.objects.filter(
            action="DEPARTMENT_CREATED", entity_id=department.id
        ).exists()

        course = Course.objects.create(
            department=department, code="TST101", title="Test Course"
        )
        assert AuditLog.objects.filter(
            action="COURSE_CREATED", entity_id=course.id
        ).exists()

        course.title = "Renamed"
        course.save(update_fields=["title", "updated_at"])
        update_log = AuditLog.objects.filter(
            action="COURSE_UPDATED", entity_id=course.id
        ).latest("created_at")
        assert update_log.old_values["title"] == "Test Course"
        assert update_log.new_values["title"] == "Renamed"


# ─────────────────────────────────────────────────────────────────────────────
# Security hardening added later: failed logins, trusted proxies, bulk-op
# coverage, RBAC coverage, diff filter, DB-level append-only trigger.
# ─────────────────────────────────────────────────────────────────────────────

LOGIN_URL = "/api/v1/auth/login/"


@pytest.fixture
def offering_setup():
    faculty = Faculty.objects.create(code="FOC", name="Computing")
    department = Department.objects.create(faculty=faculty, code="CS", name="CS")
    programme = Programme.objects.create(
        department=department, code="BSC-CS", name="BSc CS"
    )
    course = Course.objects.create(
        department=department, code="CSC101", title="Intro", credits=3, level=100
    )
    year = AcademicYear.objects.create(
        name="2026/2027", start_date="2026-09-01", end_date="2027-07-31"
    )
    semester = Semester.objects.create(
        academic_year=year,
        name="Semester 1",
        code="S1",
        sequence=1,
        start_date="2026-09-01",
        end_date="2027-01-31",
    )
    offering = CourseOffering.objects.create(
        course=course, semester=semester, programme=programme, section="A", capacity=2
    )
    return {"offering": offering}


class TestFailedLoginAudit:
    def test_wrong_password_recorded(self, api, student):
        res = api.post(
            LOGIN_URL, {"identifier": "GU2026001", "password": "wrong-pass"}
        )
        assert res.status_code == 400
        log = AuditLog.objects.filter(action="AUTH_LOGIN_FAILED").latest("created_at")
        assert log.actor_id == student.id
        assert log.entity_id == student.id
        assert log.metadata.get("reason") == "invalid_credentials"
        assert "identifier" not in log.metadata
        assert "wrong-pass" not in (
            str(log.old_values) + str(log.new_values) + str(log.metadata)
        )

    def test_unknown_identifier_recorded(self, api):
        res = api.post(LOGIN_URL, {"identifier": "ghost@x.y", "password": "x"})
        assert res.status_code == 400
        log = AuditLog.objects.filter(action="AUTH_LOGIN_FAILED").latest("created_at")
        assert log.actor is None
        assert log.entity_id is None
        assert log.metadata["identifier"] == "ghost@x.y"
        assert log.metadata.get("reason") == "invalid_credentials"

    def test_successful_login_uses_dedicated_fields(self, api, student):
        res = api.post(LOGIN_URL, {"identifier": "GU2026001", "password": "p"})
        assert res.status_code == 200
        log = AuditLog.objects.filter(action="AUTH_LOGIN").latest("created_at")
        assert log.ip_address == "127.0.0.1"
        assert "ip_address" not in log.metadata
        assert "user_agent" not in log.metadata


class TestLoginIpResolution:
    def test_spoofed_xff_ignored_without_trusted_proxy(self, api, student):
        api.post(
            LOGIN_URL,
            {"identifier": "GU2026001", "password": "p"},
            HTTP_X_FORWARDED_FOR="6.6.6.6",
        )
        log = AuditLog.objects.filter(action="AUTH_LOGIN").latest("created_at")
        assert log.ip_address == "127.0.0.1"

    def test_xff_honoured_from_trusted_proxy(self, api, student, settings):
        settings.TRUSTED_PROXY_IPS = ["127.0.0.1"]
        api.post(
            LOGIN_URL,
            {"identifier": "GU2026001", "password": "p"},
            HTTP_X_FORWARDED_FOR="9.8.7.6",
        )
        log = AuditLog.objects.filter(action="AUTH_LOGIN").latest("created_at")
        assert log.ip_address == "9.8.7.6"

    def test_request_id_recorded_in_metadata(self, api, student):
        api.post(
            LOGIN_URL,
            {"identifier": "GU2026001", "password": "p"},
            HTTP_X_REQUEST_ID="req-abc-123",
        )
        log = AuditLog.objects.filter(action="AUTH_LOGIN").latest("created_at")
        assert log.metadata.get("request_id") == "req-abc-123"


class TestBulkEnrollmentAudited:
    def test_bulk_enroll_creates_audit_records(self, api, superuser, offering_setup):
        api.force_authenticate(user=superuser)
        offering = offering_setup["offering"]
        offering.capacity = 10
        offering.save(update_fields=["capacity", "updated_at"])

        students = [
            User.objects.create_user(
                email=f"s{i}@x.y",
                university_id=f"GUB{i}",
                password="p",
                first_name="S",
                last_name=str(i),
                status="ACTIVE",
            )
            for i in range(3)
        ]
        res = api.post(
            f"/api/v1/course-offerings/{offering.id}/enrollments/bulk/",
            {"studentIds": [str(s.id) for s in students]},
            format="json",
        )
        assert res.status_code == 201
        assert res.json()["data"]["created"] == 3

        logs = AuditLog.objects.filter(
            action="ENROLLMENT_CREATED", entity_type="CourseEnrollment"
        )
        assert logs.count() == 3
        assert logs.filter(actor=superuser).count() == 3


class TestSetCurrentAudited:
    def test_previous_year_status_flip_is_audited(self, api, superuser):
        api.force_authenticate(user=superuser)
        old = AcademicYear.objects.create(
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
            status=AcademicYearStatus.ACTIVE,
            is_current=True,
        )
        new = AcademicYear.objects.create(
            name="2026/2027", start_date="2026-09-01", end_date="2027-07-31"
        )
        res = api.post(f"/api/v1/academic-years/{new.id}/set-current/")
        assert res.status_code == 200

        flip = AuditLog.objects.filter(
            action="ACADEMIC_YEAR_UPDATED", entity_id=old.id
        ).latest("created_at")
        assert flip.old_values["is_current"] == "True"
        assert flip.new_values["is_current"] == "False"
        assert flip.new_values["status"] == "COMPLETED"

        assert AuditLog.objects.filter(
            action="ACADEMIC_YEAR_SET_CURRENT", entity_id=new.id
        ).exists()


class TestRbacAudited:
    def test_role_and_permission_changes_audited(self):
        role = Role.objects.create(code="AUDITX", name="Audit X")
        assert AuditLog.objects.filter(
            action="ROLE_CREATED", entity_id=role.id
        ).exists()

        perm = Permission.objects.create(
            code="auditx.view", name="View X", module="auditx"
        )
        assert AuditLog.objects.filter(
            action="PERMISSION_CREATED", entity_id=perm.id
        ).exists()

        RBACService.set_role_permissions(role=role, permission_ids=[perm.id])
        link = AuditLog.objects.filter(action="ROLE_PERMISSION_CREATED").latest(
            "created_at"
        )
        assert link.new_values["role_id"] == str(role.id)
        assert link.new_values["permission_id"] == str(perm.id)

        RBACService.set_role_permissions(role=role, permission_ids=[])
        revoked = AuditLog.objects.filter(action="ROLE_PERMISSION_DELETED").latest(
            "created_at"
        )
        assert revoked.old_values["role_id"] == str(role.id)
        assert revoked.old_values["permission_id"] == str(perm.id)


class TestNewModelCoverage:
    def test_question_bank_question_and_option_audited(self, superuser):
        bank = QuestionBank.objects.create(title="Bank A")
        assert AuditLog.objects.filter(
            action="QUESTION_BANK_CREATED", entity_id=bank.id
        ).exists()

        question = Question.objects.create(
            question_bank=bank,
            question_type=QuestionType.MULTIPLE_CHOICE,
            text="What is 2+2?",
            created_by=superuser,
        )
        assert AuditLog.objects.filter(
            action="QUESTION_CREATED", entity_id=question.id
        ).exists()

        option = QuestionOption.objects.create(
            question=question, text="4", is_correct=True
        )
        assert AuditLog.objects.filter(
            action="QUESTION_OPTION_CREATED", entity_id=option.id
        ).exists()

    def test_file_and_attempt_audited(self, superuser, offering_setup):
        file = File.objects.create(original_name="notes.pdf", storage_key="k1")
        assert AuditLog.objects.filter(
            action="FILE_CREATED", entity_id=file.id
        ).exists()

        assessment = Assessment.objects.create(
            course_offering=offering_setup["offering"], title="Quiz 1"
        )
        attempt = AssessmentAttempt.objects.create(
            assessment=assessment, student=superuser
        )
        assert AuditLog.objects.filter(
            action="ASSESSMENT_ATTEMPT_CREATED", entity_id=attempt.id
        ).exists()


class TestDiffFilter:
    def test_noop_save_produces_no_record(self):
        faculty = Faculty.objects.create(code="F1", name="F One")
        department = Department.objects.create(
            faculty=faculty, code="D1", name="D One"
        )
        course = Course.objects.create(
            department=department, code="C1", title="T One", credits=3, level=100
        )
        course.save()
        assert not AuditLog.objects.filter(
            action="COURSE_UPDATED", entity_id=course.id
        ).exists()

        course.title = "T Two"
        course.save(update_fields=["title", "updated_at"])
        assert AuditLog.objects.filter(
            action="COURSE_UPDATED", entity_id=course.id
        ).exists()

    def test_user_noop_save_produces_no_record(self):
        user = User.objects.create_user(
            email="noop@x.y",
            university_id="GUNOOP",
            password="p",
            first_name="N",
            last_name="O",
            status="ACTIVE",
        )
        user.save()
        assert not AuditLog.objects.filter(
            action="USER_UPDATED", entity_id=user.id
        ).exists()


class TestAppendOnlyTrigger:
    def _skip_if_not_postgres(self):
        if connection.vendor != "postgresql":
            pytest.skip("append-only trigger is PostgreSQL-only")

    def test_queryset_update_blocked(self):
        self._skip_if_not_postgres()
        log = AuditService.record(action="X1", entity_type="Y")
        with pytest.raises(DatabaseError):
            AuditLog.objects.filter(pk=log.pk).update(action="HACKED")

    def test_queryset_delete_blocked(self):
        self._skip_if_not_postgres()
        log = AuditService.record(action="X2", entity_type="Y")
        with pytest.raises(DatabaseError):
            AuditLog.objects.filter(pk=log.pk).delete()


class TestRetentionPurge:
    def _skip_if_not_postgres(self):
        if connection.vendor != "postgresql":
            pytest.skip("retention purge GUC is PostgreSQL-only")

    def _insert_old_log(self, action="OLD_EVENT", days_old=400):
        table = AuditLog._meta.db_table
        created = timezone.now() - timedelta(days=days_old)
        with connection.cursor() as cursor:
            cursor.execute(
                f'INSERT INTO "{table}" '
                "(id, action, entity_type, old_values, new_values, "
                "ip_address, user_agent, metadata, created_at) "
                "VALUES (%s, %s, %s, NULL, NULL, NULL, '', %s::jsonb, %s)",
                [uuid.uuid4(), action, "Y", "{}", created],
            )
        return action

    def test_purge_removes_only_expired_records(self):
        self._skip_if_not_postgres()
        self._insert_old_log(action="OLD_1", days_old=400)
        self._insert_old_log(action="OLD_2", days_old=400)
        fresh = AuditService.record(action="FRESH", entity_type="Y")

        deleted = purge_audit_logs(days=365)

        assert deleted == 2
        assert not AuditLog.objects.filter(action="OLD_1").exists()
        assert not AuditLog.objects.filter(action="OLD_2").exists()
        assert AuditLog.objects.filter(pk=fresh.pk).exists()

    def test_purge_guc_does_not_leak(self):
        self._skip_if_not_postgres()
        self._insert_old_log(action="OLD_1", days_old=400)
        purge_audit_logs(days=365)
        # Once the purge transaction ends, deletes are blocked again.
        self._insert_old_log(action="OLD_2", days_old=400)
        with pytest.raises(DatabaseError):
            AuditLog.objects.filter(action="OLD_2").delete()

    def test_purge_disabled_by_default(self):
        self._skip_if_not_postgres()
        self._insert_old_log(action="OLD_1", days_old=400)
        # AUDIT_RETENTION_DAYS defaults to 0 (keep everything).
        assert purge_audit_logs() == 0
        assert AuditLog.objects.filter(action="OLD_1").exists()

    def test_purge_is_itself_audited(self):
        self._skip_if_not_postgres()
        self._insert_old_log(action="OLD_1", days_old=400)
        purge_audit_logs(days=365)
        record = AuditLog.objects.filter(action="AUDIT_LOG_PURGE").first()
        assert record is not None
        assert record.metadata["deleted"] == 1
        assert record.metadata["retention_days"] == 365


class TestCeleryAuditContext:
    def _make_user(self, email):
        return User.objects.create_user(
            email=email,
            university_id=f"GU{email.split('@')[0].upper()}",
            password="p",
            first_name="C",
            last_name="E",
            status="ACTIVE",
        )

    def test_capture_resolves_actor_and_request_id(self):
        user = self._make_user("celery1@x.y")
        request = SimpleNamespace(id="req-celery-1", user=user, META={})
        tokens = set_audit_context(actor=None, request=request)
        try:
            data = capture_audit_context()
        finally:
            reset_audit_context(tokens)
        assert data == {"actor_id": str(user.id), "request_id": "req-celery-1"}

    def test_capture_without_context_is_empty(self):
        assert capture_audit_context() == {}

    def test_apply_restores_actor_and_request_id(self):
        user = self._make_user("celery2@x.y")
        with apply_audit_context(
            {"actor_id": str(user.id), "request_id": "req-celery-2"}
        ):
            assert get_audit_actor().pk == user.pk
            assert get_audit_request().id == "req-celery-2"
        assert get_audit_actor() is None
        assert get_audit_request() is None

    def test_apply_with_unknown_actor_falls_back_to_none(self):
        with apply_audit_context(
            {"actor_id": str(uuid.uuid4()), "request_id": "req-celery-3"}
        ):
            assert get_audit_actor() is None
            assert get_audit_request().id == "req-celery-3"

    def test_apply_async_injects_context_header(self, monkeypatch):
        user = self._make_user("celery3@x.y")
        captured = {}

        def fake_apply_async(self, args=None, kwargs=None, **options):
            captured["options"] = options

        monkeypatch.setattr(CeleryBaseTask, "apply_async", fake_apply_async)
        request = SimpleNamespace(id="req-celery-4", user=user, META={})
        tokens = set_audit_context(actor=None, request=request)
        try:
            AuditAwareTask().apply_async(args=(1,), kwargs={"a": 2}, headers={"x": 1})
        finally:
            reset_audit_context(tokens)
        assert captured["options"]["headers"] == {
            "x": 1,
            "audit_context": {"actor_id": str(user.id), "request_id": "req-celery-4"},
        }

    def test_apply_async_without_context_adds_no_header(self, monkeypatch):
        captured = {}

        def fake_apply_async(self, args=None, kwargs=None, **options):
            captured["options"] = options

        monkeypatch.setattr(CeleryBaseTask, "apply_async", fake_apply_async)
        AuditAwareTask().apply_async(args=())
        assert "headers" not in captured["options"]

    def test_eager_task_inherits_caller_context(self):
        user = self._make_user("celery4@x.y")
        request = SimpleNamespace(id="req-e2e", user=user, META={})
        tokens = set_audit_context(actor=None, request=request)
        try:
            _audited_e2e_task.delay()
        finally:
            reset_audit_context(tokens)
        record = AuditLog.objects.filter(action="COURSE_CREATED").first()
        assert record is not None
        assert record.actor_id == user.id
        assert record.metadata.get("request_id") == "req-e2e"

    def test_worker_call_restores_context_from_headers(self):
        user = self._make_user("celery5@x.y")
        fake_request = SimpleNamespace(
            headers={
                "audit_context": {
                    "actor_id": str(user.id),
                    "request_id": "req-worker",
                }
            }
        )
        # The tracer pushes the request directly onto the task's stack
        # (celery/app/trace.py: push_request = request_stack.push), then
        # calls the task because our class overrides __call__.
        _audited_probe_task.request_stack.push(fake_request)
        try:
            actor, request_id = _audited_probe_task()
        finally:
            _audited_probe_task.request_stack.pop()
        assert actor is not None and actor.pk == user.pk
        assert request_id == "req-worker"
        assert get_audit_actor() is None
        assert get_audit_request() is None


class TestFailClosedAudit:
    def test_validation_failure_raises_when_fail_closed(self):
        with override_settings(AUDIT_FAIL_CLOSED=True):
            with pytest.raises(ValueError):
                AuditService.record(action="")

    def test_validation_failure_swallowed_by_default(self):
        assert AuditService.record(action="") is None

    def test_write_failure_raises_when_fail_closed(self, monkeypatch):
        def boom(**kwargs):
            raise RuntimeError("db down")

        monkeypatch.setattr(AuditLog.objects, "create", boom)
        with override_settings(AUDIT_FAIL_CLOSED=True):
            with pytest.raises(RuntimeError):
                AuditService.record(action="X", entity_type="Y")

    def test_write_failure_swallowed_by_default(self, monkeypatch):
        def boom(**kwargs):
            raise RuntimeError("db down")

        monkeypatch.setattr(AuditLog.objects, "create", boom)
        assert AuditService.record(action="X", entity_type="Y") is None
