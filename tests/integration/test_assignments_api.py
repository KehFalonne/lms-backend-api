import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIClient

from apps.accounts.models import Permission, Role, RolePermission, RoleScope, UserRole
from apps.academics.models import AcademicYear, Semester
from apps.assignments.models import (
    Assignment,
    AssignmentStatus,
    AssignmentSubmission,
    PeerReview,
    SubmissionStatus,
    SubmissionType,
)
from apps.courses.models import (
    Course,
    CourseEnrollment,
    CourseInstructor,
    CourseOffering,
    EnrollmentStatus,
    TeachingRole,
)
from apps.university.models import Department, Faculty, Programme

User = get_user_model()
pytestmark = pytest.mark.django_db


def _assign_lecturer_permissions(user):
    role, _ = Role.objects.get_or_create(
        code="LECTURER",
        defaults={"name": "Lecturer", "is_system_role": True},
    )
    permission_codes = (
        "assignments.view",
        "assignments.create",
        "assignments.update",
        "assignments.delete",
        "assignments.grade",
    )
    for code in permission_codes:
        permission, _ = Permission.objects.get_or_create(
            code=code,
            defaults={"name": code.replace(".", " ").title(), "module": "assignments"},
        )
        RolePermission.objects.get_or_create(role=role, permission=permission)
    UserRole.objects.get_or_create(
        user=user, role=role, scope_type=RoleScope.GLOBAL
    )


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def admin():
    return User.objects.create_superuser(
        email="root@x.y",
        university_id="GU0001",
        password="p",
        first_name="A",
        last_name="B",
    )


@pytest.fixture
def lecturer():
    user = User.objects.create_user(
        email="lec@x.y",
        university_id="GU2",
        password="p",
        first_name="Jane",
        last_name="L",
        status="ACTIVE",
    )
    _assign_lecturer_permissions(user)
    return user


@pytest.fixture
def student():
    return User.objects.create_user(
        email="stu@x.y",
        university_id="GU3",
        password="p",
        first_name="John",
        last_name="S",
        status="ACTIVE",
    )


@pytest.fixture
def other_student():
    return User.objects.create_user(
        email="s2@x.y",
        university_id="GU4",
        password="p",
        first_name="Mary",
        last_name="T",
        status="ACTIVE",
    )


@pytest.fixture
def setup(lecturer, student):
    f = Faculty.objects.create(code="FOC", name="Computing")
    d = Department.objects.create(faculty=f, code="CS", name="CS")
    p = Programme.objects.create(department=d, code="BSC-CS", name="BSc")
    c = Course.objects.create(
        department=d, code="CSC101", title="Intro", credits=3, level=100
    )
    y = AcademicYear.objects.create(
        name="2026/2027", start_date="2026-09-01", end_date="2027-07-31"
    )
    s = Semester.objects.create(
        academic_year=y,
        name="S1",
        code="S1",
        sequence=1,
        start_date="2026-09-01",
        end_date="2027-01-31",
    )
    o = CourseOffering.objects.create(course=c, semester=s, programme=p, section="A")
    CourseInstructor.objects.create(
        course_offering=o,
        user=lecturer,
        teaching_role=TeachingRole.PRIMARY_INSTRUCTOR,
        can_manage_content=True,
        can_grade=True,
    )
    CourseEnrollment.objects.create(
        course_offering=o,
        student=student,
        status=EnrollmentStatus.ACTIVE,
    )
    return {"offering": o, "lecturer": lecturer, "student": student}


class TestAssignmentCRUD:
    def _url(self, oid):
        return f"/api/v1/course-offerings/{oid}/assignments/"

    def test_lecturer_creates(self, api, lecturer, setup):
        api.force_authenticate(user=lecturer)
        due = (timezone.now() + timedelta(days=7)).isoformat()
        res = api.post(
            self._url(setup["offering"].id),
            {
                "title": "Essay 1",
                "description": "Write 500 words.",
                "maxScore": "20.00",
                "dueAt": due,
                "submissionType": "TEXT_ENTRY",
                "peerReviewEnabled": True,
            },
            format="json",
        )
        assert res.status_code == 201
        assert res.json()["data"]["status"] == "DRAFT"
        assert res.json()["data"]["peerReviewEnabled"] is True

    def test_publish_flow(self, api, lecturer, setup):
        api.force_authenticate(user=lecturer)
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Test",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            created_by=lecturer,
        )
        res = api.post(f"/api/v1/assignments/{a.id}/publish/")
        assert res.status_code == 200
        a.refresh_from_db()
        assert a.status == AssignmentStatus.PUBLISHED

    def test_student_cannot_create(self, api, student, setup):
        api.force_authenticate(user=student)
        res = api.post(
            self._url(setup["offering"].id),
            {
                "title": "Nope",
                "dueAt": (timezone.now() + timedelta(days=1)).isoformat(),
            },
            format="json",
        )
        assert res.status_code == 403

    def test_lecturer_updates(self, api, lecturer, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Original",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            created_by=lecturer,
        )
        api.force_authenticate(user=lecturer)
        res = api.patch(
            f"/api/v1/assignments/{a.id}/",
            {"title": "Edited", "maxScore": "30.00", "description": "New questions"},
            format="json",
        )
        assert res.status_code == 200
        a.refresh_from_db()
        assert a.title == "Edited"
        assert str(a.max_score) == "30.00"
        assert a.description == "New questions"

    def test_student_cannot_update(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Original",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            created_by=setup["lecturer"],
        )
        api.force_authenticate(user=student)
        res = api.patch(
            f"/api/v1/assignments/{a.id}/",
            {"title": "Hacked"},
            format="json",
        )
        assert res.status_code == 403


class TestSubmissionAdditional:
    def _submission_url(self, aid):
        return f"/api/v1/assignments/{aid}/submissions/"

    def test_student_submits(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            max_attempts=1,
        )
        api.force_authenticate(user=student)
        res = api.post(
            self._submission_url(a.id),
            {"textContent": "Here is my essay."},
            format="json",
        )
        assert res.status_code == 201
        body = res.json()["data"]
        assert body["status"] == "SUBMITTED"
        assert body["textContent"] == "Here is my essay."

    def test_non_enrolled_blocked(self, api, other_student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
        )
        api.force_authenticate(user=other_student)
        res = api.post(
            self._submission_url(a.id),
            {"textContent": "hello"},
            format="json",
        )
        assert res.status_code == 400
        assert "not enrolled" in res.json()["message"].lower()


class TestPeerReviews:
    def test_scheduled_task_allocates_due_reviews(
        self, other_student, student, setup, monkeypatch
    ):
        from apps.assignments.tasks import assign_due_peer_reviews_task
        from apps.university.services.settings_service import PlatformSettings

        monkeypatch.setattr(PlatformSettings, "is_enabled", lambda key: True)
        CourseEnrollment.objects.create(
            course_offering=setup["offering"],
            student=other_student,
            status=EnrollmentStatus.ACTIVE,
        )
        due_at = timezone.now() - timedelta(hours=1)
        assignment = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Scheduled peer review",
            due_at=due_at,
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            peer_review_enabled=True,
        )
        for participant in (student, other_student):
            AssignmentSubmission.objects.create(
                assignment=assignment,
                student=participant,
                status=SubmissionStatus.SUBMITTED,
                submitted_at=due_at - timedelta(minutes=5),
                text_content="Submitted work.",
            )

        assign_due_peer_reviews_task.run()

        assert PeerReview.objects.filter(assignment=assignment).count() == 2

    def test_anonymous_automatic_reviews_and_feedback(self, api, student, other_student, setup, monkeypatch):
        from apps.university.services.settings_service import PlatformSettings

        monkeypatch.setattr(PlatformSettings, "is_enabled", lambda key: True)
        CourseEnrollment.objects.create(
            course_offering=setup["offering"],
            student=other_student,
            status=EnrollmentStatus.ACTIVE,
        )
        third_student = User.objects.create_user(
            email="s3@x.y",
            university_id="GU5",
            password="p",
            first_name="Alex",
            last_name="R",
            status="ACTIVE",
        )
        CourseEnrollment.objects.create(
            course_offering=setup["offering"],
            student=third_student,
            status=EnrollmentStatus.ACTIVE,
        )

        due_at = timezone.now() - timedelta(days=1)
        assignment = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Peer-reviewed essay",
            due_at=due_at,
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            peer_review_enabled=True,
        )
        submissions = [
            AssignmentSubmission.objects.create(
                assignment=assignment,
                student=participant,
                status=SubmissionStatus.SUBMITTED,
                submitted_at=due_at - timedelta(hours=1),
                text_content=f"Work from {participant.first_name}.",
            )
            for participant in (student, other_student, third_student)
        ]

        api.force_authenticate(user=student)
        response = api.get(f"/api/v1/assignments/{assignment.id}/peer-reviews/")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["enabled"] is True
        assert len(data["reviews"]) == 2
        own_submission_id = str(
            next(submission.id for submission in submissions if submission.student_id == student.id)
        )
        assert all(task["submissionId"] != own_submission_id for task in data["reviews"])
        assert all("student" not in task for task in data["reviews"])
        assert PeerReview.objects.filter(assignment=assignment).count() == 6

        review_id = data["reviews"][0]["id"]
        submitted = api.post(
            f"/api/v1/peer-reviews/{review_id}/submit/",
            {"feedback": "The argument is clear; add evidence to strengthen the conclusion."},
            format="json",
        )
        assert submitted.status_code == 200
        assert submitted.json()["data"]["submittedAt"] is not None

        api.force_authenticate(user=setup["lecturer"])
        lecturer_response = api.get(
            f"/api/v1/assignments/{assignment.id}/peer-reviews/"
        )
        lecturer_data = lecturer_response.json()["data"]
        assert lecturer_data["isLecturer"] is True
        assert lecturer_data["reviews"][0]["reviewerName"]

        incoming_review = PeerReview.objects.filter(
            assignment=assignment,
            submission__student=student,
        ).exclude(reviewer=student).first()
        incoming_review.feedback = "Your examples support the main argument well."
        incoming_review.submitted_at = timezone.now() - timedelta(days=8)
        incoming_review.save(update_fields=["feedback", "submitted_at", "updated_at"])
        assignment.due_at = timezone.now() - timedelta(days=8)
        assignment.save(update_fields=["due_at"])
        api.force_authenticate(user=student)
        received = api.get(f"/api/v1/assignments/{assignment.id}/peer-reviews/")
        received_data = received.json()["data"]
        assert received_data["receivedFeedback"][0]["feedback"] == incoming_review.feedback
        assert "reviewer" not in received_data["receivedFeedback"][0]

    def test_global_switch_blocks_assignment_reviews(self, api, student, setup, monkeypatch):
        from apps.university.services.settings_service import PlatformSettings

        monkeypatch.setattr(PlatformSettings, "is_enabled", lambda key: False)
        assignment = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Disabled peer review",
            due_at=timezone.now() - timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            peer_review_enabled=True,
        )
        api.force_authenticate(user=student)

        response = api.get(f"/api/v1/assignments/{assignment.id}/peer-reviews/")

        assert response.status_code == 200
        assert response.json()["data"]["enabled"] is False
        assert response.json()["data"]["reviews"] == []
        assert not PeerReview.objects.filter(assignment=assignment).exists()

    def test_expired_review_window_does_not_create_tasks(
        self, api, student, other_student, setup, monkeypatch
    ):
        from apps.university.services.settings_service import PlatformSettings

        monkeypatch.setattr(PlatformSettings, "is_enabled", lambda key: True)
        CourseEnrollment.objects.create(
            course_offering=setup["offering"],
            student=other_student,
            status=EnrollmentStatus.ACTIVE,
        )
        due_at = timezone.now() - timedelta(days=8)
        assignment = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Expired peer review",
            due_at=due_at,
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            peer_review_enabled=True,
        )
        for participant in (student, other_student):
            AssignmentSubmission.objects.create(
                assignment=assignment,
                student=participant,
                status=SubmissionStatus.SUBMITTED,
                submitted_at=due_at - timedelta(hours=1),
                text_content="Submitted on time.",
            )

        api.force_authenticate(user=student)
        response = api.get(f"/api/v1/assignments/{assignment.id}/peer-reviews/")

        assert response.status_code == 200
        assert response.json()["data"]["isClosed"] is True
        assert response.json()["data"]["reviews"] == []
        assert not PeerReview.objects.filter(assignment=assignment).exists()


class TestSubmission:
    def _submission_url(self, aid):
        return f"/api/v1/assignments/{aid}/submissions/"

    def test_max_attempts_enforced(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            max_attempts=1,
        )
        AssignmentSubmission.objects.create(
            assignment=a,
            student=student,
            attempt_number=1,
            status=SubmissionStatus.SUBMITTED,
            submitted_at=timezone.now(),
            text_content="first",
        )
        api.force_authenticate(user=student)
        res = api.post(
            self._submission_url(a.id),
            {"textContent": "second"},
            format="json",
        )
        assert res.status_code == 400

    def test_late_blocked_when_disallowed(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() - timedelta(days=1),
            allow_late_submission=False,
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
        )
        api.force_authenticate(user=student)
        res = api.post(
            self._submission_url(a.id),
            {"textContent": "x"},
            format="json",
        )
        assert res.status_code == 400

    def test_my_submission(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
        )
        AssignmentSubmission.objects.create(
            assignment=a,
            student=student,
            status=SubmissionStatus.SUBMITTED,
            submitted_at=timezone.now(),
            text_content="hi",
        )
        api.force_authenticate(user=student)
        res = api.get(f"/api/v1/assignments/{a.id}/submission/")
        assert res.status_code == 200
        assert res.json()["data"]["textContent"] == "hi"


class TestAssignmentList:
    def _url(self, oid):
        return f"/api/v1/course-offerings/{oid}/assignments/"

    def _draft(self, offering, lecturer):
        return Assignment.objects.create(
            course_offering=offering,
            title="Hidden draft",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            created_by=lecturer,
        )

    def test_lecturer_sees_drafts(self, api, lecturer, setup):
        draft = self._draft(setup["offering"], lecturer)
        Assignment.objects.create(
            course_offering=setup["offering"],
            title="Live",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            created_by=lecturer,
        )
        api.force_authenticate(user=lecturer)
        res = api.get(self._url(setup["offering"].id))
        assert res.status_code == 200
        statuses = {item["id"]: item["status"] for item in res.json()["data"]}
        assert statuses[str(draft.id)] == "DRAFT"

    def test_lecturer_gets_full_detail_shape(self, api, lecturer, setup):
        draft = self._draft(setup["offering"], lecturer)
        draft.description = "Full question text."
        draft.save(update_fields=["description"])
        api.force_authenticate(user=lecturer)
        res = api.get(self._url(setup["offering"].id))
        assert res.status_code == 200
        item = next(i for i in res.json()["data"] if i["id"] == str(draft.id))
        assert item["description"] == "Full question text."
        assert "attachments" in item
        assert "maxAttempts" in item

    def test_student_sees_only_published(self, api, student, setup):
        draft = self._draft(setup["offering"], setup["lecturer"])
        live = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Live",
            due_at=timezone.now() + timedelta(days=7),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            created_by=setup["lecturer"],
        )
        api.force_authenticate(user=student)
        res = api.get(self._url(setup["offering"].id))
        assert res.status_code == 200
        ids = {str(item["id"]) for item in res.json()["data"]}
        assert ids == {str(live.id)}
        assert str(draft.id) not in ids

    def test_other_student_sees_only_published(self, api, other_student, setup):
        draft = self._draft(setup["offering"], setup["lecturer"])
        api.force_authenticate(user=other_student)
        res = api.get(self._url(setup["offering"].id))
        assert res.status_code == 200
        ids = {str(item["id"]) for item in res.json()["data"]}
        assert str(draft.id) not in ids


class TestGrading:
    def test_lecturer_grades(self, api, lecturer, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            max_score=20,
        )
        s = AssignmentSubmission.objects.create(
            assignment=a,
            student=student,
            status=SubmissionStatus.SUBMITTED,
            submitted_at=timezone.now(),
            text_content="hi",
        )
        api.force_authenticate(user=lecturer)
        res = api.patch(
            f"/api/v1/assignment-submissions/{s.id}/grade/",
            {"score": "18.00", "feedback": "Great work!"},
            format="json",
        )
        assert res.status_code == 200
        s.refresh_from_db()
        assert s.status == SubmissionStatus.GRADED
        assert str(s.score) == "18.00"
        assert s.feedback == "Great work!"

    def test_score_out_of_range(self, api, lecturer, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
            max_score=20,
        )
        s = AssignmentSubmission.objects.create(
            assignment=a,
            student=student,
            status=SubmissionStatus.SUBMITTED,
            submitted_at=timezone.now(),
            text_content="x",
        )
        api.force_authenticate(user=lecturer)
        res = api.patch(
            f"/api/v1/assignment-submissions/{s.id}/grade/",
            {"score": "25.00"},
            format="json",
        )
        assert res.status_code == 400

    def test_student_cannot_grade(self, api, student, setup):
        a = Assignment.objects.create(
            course_offering=setup["offering"],
            title="Essay",
            due_at=timezone.now() + timedelta(days=1),
            submission_type=SubmissionType.TEXT_ENTRY,
            status=AssignmentStatus.PUBLISHED,
        )
        s = AssignmentSubmission.objects.create(
            assignment=a,
            student=student,
            status=SubmissionStatus.SUBMITTED,
            submitted_at=timezone.now(),
            text_content="x",
        )
        api.force_authenticate(user=student)
        res = api.patch(
            f"/api/v1/assignment-submissions/{s.id}/grade/",
            {"score": "18"},
            format="json",
        )
        assert res.status_code == 403
