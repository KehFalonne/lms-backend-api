import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.accounts.models import Permission, Role, RolePermission, RoleScope, UserRole
from apps.academics.models import AcademicYear, Semester
from apps.courses.models import (
    Course,
    CourseEnrollment,
    CourseInstructor,
    CourseOffering,
    EnrollmentStatus,
    OfferingStatus,
    TeachingRole,
)
from apps.university.models import Department, Faculty, Programme

User = get_user_model()
pytestmark = pytest.mark.django_db


def _assign_role(user, code, permission_codes):
    role, _ = Role.objects.get_or_create(
        code=code,
        defaults={"name": code.replace("_", " ").title(), "is_system_role": True},
    )
    for permission_code in permission_codes:
        permission, _ = Permission.objects.get_or_create(
            code=permission_code,
            defaults={
                "name": permission_code.replace(".", " ").title(),
                "module": permission_code.split(".", 1)[0],
            },
        )
        RolePermission.objects.get_or_create(role=role, permission=permission)
    UserRole.objects.get_or_create(user=user, role=role, scope_type=RoleScope.GLOBAL)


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
    return User.objects.create_user(
        email="lec@x.y",
        university_id="GU0002",
        password="p",
        first_name="Jane",
        last_name="Lecturer",
        status="ACTIVE",
    )


@pytest.fixture
def student():
    return User.objects.create_user(
        email="stu@x.y",
        university_id="GU3",
        password="p",
        first_name="John",
        last_name="Student",
        status="ACTIVE",
    )


@pytest.fixture
def another_student():
    return User.objects.create_user(
        email="stu2@x.y",
        university_id="GU4",
        password="p",
        first_name="Mary",
        last_name="Learner",
        status="ACTIVE",
    )


@pytest.fixture
def offering_setup():
    f = Faculty.objects.create(code="FOC", name="Computing")
    d = Department.objects.create(faculty=f, code="CS", name="CS")
    p = Programme.objects.create(department=d, code="BSC-CS", name="BSc CS")
    c = Course.objects.create(
        department=d, code="CSC101", title="Intro", credits=3, level=100
    )
    y = AcademicYear.objects.create(
        name="2026/2027", start_date="2026-09-01", end_date="2027-07-31"
    )
    s = Semester.objects.create(
        academic_year=y,
        name="Semester 1",
        code="S1",
        sequence=1,
        start_date="2026-09-01",
        end_date="2027-01-31",
    )
    o = CourseOffering.objects.create(
        course=c, semester=s, programme=p, section="A", capacity=2
    )
    return {"course": c, "semester": s, "programme": p, "offering": o}


class TestCourseOfferings:
    url = "/api/v1/course-offerings/"

    def test_list_requires_auth(self, api):
        assert api.get(self.url).status_code == 401

    def test_admin_can_create(self, api, admin, offering_setup):
        api.force_authenticate(user=admin)
        c = offering_setup["course"]
        s = offering_setup["semester"]
        p = offering_setup["programme"]
        res = api.post(
            self.url,
            {
                "courseId": str(c.id),
                "semesterId": str(s.id),
                "programmeId": str(p.id),
                "section": "B",
                "capacity": 50,
            },
            format="json",
        )
        assert res.status_code == 201
        assert res.json()["data"]["section"] == "B"

    def test_student_cannot_create(self, api, student, offering_setup):
        api.force_authenticate(user=student)
        res = api.post(
            self.url,
            {
                "courseId": str(offering_setup["course"].id),
                "semesterId": str(offering_setup["semester"].id),
                "programmeId": str(offering_setup["programme"].id),
                "section": "C",
            },
            format="json",
        )
        assert res.status_code == 403

    def test_publish_lifecycle(self, api, admin, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        res = api.post(f"{self.url}{o.id}/publish/")
        assert res.status_code == 200
        o.refresh_from_db()
        assert o.status == OfferingStatus.ACTIVE

    def test_publish_wrong_status_blocked(self, api, admin, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        o.status = OfferingStatus.COMPLETED
        o.save()
        res = api.post(f"{self.url}{o.id}/publish/")
        assert res.status_code == 400


class TestInstructors:
    def _url(self, offering_id):
        return f"/api/v1/course-offerings/{offering_id}/instructors/"

    def test_assign_instructor(self, api, admin, lecturer, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        res = api.post(
            self._url(o.id),
            {
                "userId": str(lecturer.id),
                "teachingRole": "PRIMARY_INSTRUCTOR",
                "canGrade": True,
                "canManageContent": True,
            },
            format="json",
        )
        assert res.status_code == 201
        assert CourseInstructor.objects.filter(
            course_offering=o, user=lecturer
        ).exists()

    def test_duplicate_instructor_blocked(self, api, admin, lecturer, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        CourseInstructor.objects.create(
            course_offering=o,
            user=lecturer,
            teaching_role=TeachingRole.INSTRUCTOR,
        )
        res = api.post(
            self._url(o.id),
            {"userId": str(lecturer.id), "teachingRole": "INSTRUCTOR"},
            format="json",
        )
        assert res.status_code == 409


class TestEnrollments:
    def _url(self, offering_id):
        return f"/api/v1/course-offerings/{offering_id}/enrollments/"

    def test_staff_can_enroll(self, api, admin, student, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        res = api.post(
            self._url(o.id),
            {"studentId": str(student.id)},
            format="json",
        )
        assert res.status_code == 201
        assert CourseEnrollment.objects.filter(
            course_offering=o, student=student
        ).exists()

    def test_student_cannot_enroll_others(
        self, api, student, another_student, offering_setup
    ):
        api.force_authenticate(user=student)
        o = offering_setup["offering"]
        res = api.post(
            self._url(o.id),
            {"studentId": str(another_student.id)},
            format="json",
        )
        assert res.status_code == 403

    def test_duplicate_enrollment_blocked(self, api, admin, student, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        CourseEnrollment.objects.create(course_offering=o, student=student)
        res = api.post(
            self._url(o.id),
            {"studentId": str(student.id)},
            format="json",
        )
        assert res.status_code == 409

    def test_bulk_enroll(self, api, admin, student, another_student, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        o.capacity = 10
        o.save()
        res = api.post(
            f"{self._url(o.id)}bulk/",
            {"studentIds": [str(student.id), str(another_student.id)]},
            format="json",
        )
        assert res.status_code == 201
        assert res.json()["data"]["created"] == 2

    def test_my_courses(self, api, student, offering_setup):
        api.force_authenticate(user=student)
        o = offering_setup["offering"]
        CourseEnrollment.objects.create(course_offering=o, student=student)
        res = api.get("/api/v1/my/courses/")
        assert res.status_code == 200
        assert len(res.json()["data"]) == 1


class TestModulesAndContent:
    def test_create_module_and_content(self, api, admin, offering_setup):
        api.force_authenticate(user=admin)
        o = offering_setup["offering"]
        res = api.post(
            f"/api/v1/course-offerings/{o.id}/modules/",
            {"title": "Introduction", "position": 1, "isPublished": True},
            format="json",
        )
        assert res.status_code == 201
        module_id = res.json()["data"]["id"]

        res = api.post(
            f"/api/v1/modules/{module_id}/content/",
            {
                "title": "Week 1 lecture",
                "contentType": "TEXT",
                "body": "Welcome.",
                "isPublished": True,
            },
            format="json",
        )
        assert res.status_code == 201

        res = api.get(f"/api/v1/modules/{module_id}/content/")
        assert res.status_code == 200
        assert len(res.json()["data"]) == 1


class TestMyTeachingCourses:
    url = "/api/v1/my/teaching-courses/"

    def test_instructor_sees_only_own_offerings(self, api, lecturer, offering_setup):
        api.force_authenticate(user=lecturer)
        CourseInstructor.objects.create(
            course_offering=offering_setup["offering"],
            user=lecturer,
            teaching_role=TeachingRole.PRIMARY_INSTRUCTOR,
            can_manage_content=True,
            can_grade=True,
        )
        res = api.get(self.url)
        assert res.status_code == 200
        rows = res.json()["data"]
        assert len(rows) == 1
        assert rows[0]["id"] == str(offering_setup["offering"].id)
        assert rows[0]["canManageContent"] is True
        assert rows[0]["canGrade"] is True

    def test_admin_without_instructor_link_sees_none(self, api, admin, offering_setup):
        api.force_authenticate(user=admin)
        assert not CourseInstructor.objects.filter(user=admin).exists()
        res = api.get(self.url)
        assert res.status_code == 200
        assert res.json()["data"] == []

    def test_staff_without_instructor_link_sees_none(self, api, offering_setup):
        staff = User.objects.create_user(
            email="staff@x.y",
            university_id="GU0009",
            password="p",
            status="ACTIVE",
            is_staff=True,
        )
        api.force_authenticate(user=staff)
        assert not CourseInstructor.objects.filter(user=staff).exists()
        res = api.get(self.url)
        assert res.status_code == 200
        assert res.json()["data"] == []

    def test_non_instructor_user_sees_none(self, api, lecturer, offering_setup):
        api.force_authenticate(user=lecturer)
        assert not CourseInstructor.objects.filter(user=lecturer).exists()
        res = api.get(self.url)
        assert res.status_code == 200
        assert res.json()["data"] == []

    def test_lecturer_with_global_role_still_sees_only_own_offerings(
        self, api, lecturer, offering_setup
    ):
        # GLOBAL is the default scope for ordinary roles (e.g. LECTURER), so it
        # must not grant the all-offerings admin view.
        role = Role.objects.create(code="LECTURER", name="Lecturer")
        UserRole.objects.create(user=lecturer, role=role, scope_type=RoleScope.GLOBAL)
        CourseInstructor.objects.create(
            course_offering=offering_setup["offering"],
            user=lecturer,
            teaching_role=TeachingRole.PRIMARY_INSTRUCTOR,
            can_manage_content=True,
            can_grade=True,
        )
        api.force_authenticate(user=lecturer)
        res = api.get(self.url)
        assert res.status_code == 200
        rows = res.json()["data"]
        assert len(rows) == 1
        assert rows[0]["id"] == str(offering_setup["offering"].id)


@pytest.fixture
def staff_user():
    user = User.objects.create_user(
        email="staff@x.y",
        university_id="GU0009",
        password="p",
        first_name="Sam",
        last_name="Staff",
        status="ACTIVE",
        is_staff=True,
    )
    _assign_role(user, "STAFF_TEST", ["enrollments.manage", "users.view"])
    return user


class TestOfferingInstructorNames:
    url = "/api/v1/course-offerings/"

    def test_offering_payload_includes_instructor_names(
        self, api, admin, lecturer, offering_setup
    ):
        api.force_authenticate(user=admin)
        CourseInstructor.objects.create(
            course_offering=offering_setup["offering"],
            user=lecturer,
            teaching_role=TeachingRole.PRIMARY_INSTRUCTOR,
            can_manage_content=True,
        )
        res = api.get(self.url)
        assert res.status_code == 200
        rows = res.json()["data"]
        match = next(
            r for r in rows if r["id"] == str(offering_setup["offering"].id)
        )
        assert match["instructors"] == [
            {
                "id": str(
                    CourseInstructor.objects.get(
                        course_offering=offering_setup["offering"]
                    ).id
                ),
                "fullName": "Jane Lecturer",
                "teachingRole": "PRIMARY_INSTRUCTOR",
            }
        ]
        assert match["instructorCount"] == 1


class TestStaffPendingEnrollments:
    url = "/api/v1/staff/pending-enrollments/"

    def test_staff_sees_pending_across_offerings(
        self, api, staff_user, student, another_student, offering_setup
    ):
        api.force_authenticate(user=staff_user)
        o1 = offering_setup["offering"]
        o2 = CourseOffering.objects.create(
            course=offering_setup["course"],
            semester=offering_setup["semester"],
            programme=offering_setup["programme"],
            section="B",
            capacity=50,
        )
        CourseEnrollment.objects.create(
            course_offering=o1, student=student, status=EnrollmentStatus.PENDING
        )
        CourseEnrollment.objects.create(
            course_offering=o2,
            student=another_student,
            status=EnrollmentStatus.PENDING,
        )
        CourseEnrollment.objects.create(
            course_offering=o1, student=another_student, status=EnrollmentStatus.ACTIVE
        )

        res = api.get(self.url)
        assert res.status_code == 200
        rows = res.json()["data"]
        assert len(rows) == 2
        assert {r["student"]["id"] for r in rows} == {
            str(student.id),
            str(another_student.id),
        }
        assert all(r["status"] == "PENDING" for r in rows)
        by_student = {r["student"]["id"]: r for r in rows}
        assert by_student[str(student.id)]["courseOffering"]["course"]["code"] == "CSC101"
        assert by_student[str(student.id)]["courseOffering"]["section"] == "A"
        assert by_student[str(another_student.id)]["courseOffering"]["section"] == "B"

    def test_superuser_sees_pending(self, api, admin, student, offering_setup):
        api.force_authenticate(user=admin)
        CourseEnrollment.objects.create(
            course_offering=offering_setup["offering"],
            student=student,
            status=EnrollmentStatus.PENDING,
        )
        res = api.get(self.url)
        assert res.status_code == 200
        assert len(res.json()["data"]) == 1

    def test_non_staff_forbidden(self, api, lecturer, offering_setup):
        api.force_authenticate(user=lecturer)
        assert api.get(self.url).status_code == 403

    def test_student_forbidden(self, api, student, offering_setup):
        api.force_authenticate(user=student)
        assert api.get(self.url).status_code == 403


class TestStudentEnrollmentHistory:
    def url(self, student_id):
        return f"/api/v1/students/{student_id}/enrollments/"

    def test_staff_sees_student_history(
        self, api, staff_user, student, another_student, offering_setup
    ):
        api.force_authenticate(user=staff_user)
        o = offering_setup["offering"]
        CourseEnrollment.objects.create(
            course_offering=o, student=student, status=EnrollmentStatus.ACTIVE
        )
        CourseEnrollment.objects.create(
            course_offering=o, student=another_student, status=EnrollmentStatus.ACTIVE
        )

        res = api.get(self.url(student.id))
        assert res.status_code == 200
        rows = res.json()["data"]
        assert len(rows) == 1
        assert rows[0]["status"] == "ACTIVE"
        assert rows[0]["courseOffering"]["course"]["code"] == "CSC101"
        assert rows[0]["student"]["id"] == str(student.id)

    def test_unknown_student_404(self, api, staff_user):
        import uuid

        api.force_authenticate(user=staff_user)
        res = api.get(self.url(uuid.uuid4()))
        assert res.status_code == 404

    def test_non_staff_forbidden(self, api, lecturer, student):
        api.force_authenticate(user=lecturer)
        assert api.get(self.url(student.id)).status_code == 403


class TestStudentGradesSummary:
    def url(self, student_id):
        return f"/api/v1/students/{student_id}/grades/summary/"

    def test_staff_sees_empty_summary(self, api, staff_user, student):
        api.force_authenticate(user=staff_user)
        res = api.get(self.url(student.id))
        assert res.status_code == 200
        assert res.json()["data"] == []

    def test_summary_includes_course_results(self, api, staff_user, student, offering_setup):
        from apps.grading.models import Grade, GradeItem

        api.force_authenticate(user=staff_user)
        item = GradeItem.objects.create(
            course_offering=offering_setup["offering"],
            name="Quiz 1",
            max_score=100,
        )
        Grade.objects.create(grade_item=item, student=student, score=85)

        res = api.get(self.url(student.id))
        assert res.status_code == 200
        rows = res.json()["data"]
        assert len(rows) == 1
        assert rows[0]["courseCode"] == "CSC101"
        assert rows[0]["section"] == "A"
        assert rows[0]["percentage"] == "85.00"
        assert rows[0]["letterGrade"] == "B"

    def test_unknown_student_404(self, api, staff_user):
        import uuid

        api.force_authenticate(user=staff_user)
        assert api.get(self.url(uuid.uuid4())).status_code == 404

    def test_non_staff_forbidden(self, api, lecturer, student):
        api.force_authenticate(user=lecturer)
        assert api.get(self.url(student.id)).status_code == 403
