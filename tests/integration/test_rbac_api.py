from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import (
    Permission,
    Role,
    RolePermission,
    RoleScope,
    UserRole,
)

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def superuser():
    return User.objects.create_superuser(
        email="root@x.y",
        university_id="GU0001",
        password="p",
        first_name="A",
        last_name="B",
    )


@pytest.fixture
def student():
    return User.objects.create_user(
        email="s@x.y",
        university_id="GU2",
        password="p",
        first_name="A",
        last_name="B",
        status="ACTIVE",
    )


@pytest.fixture
def seeded_roles():
    student_role = Role.objects.create(
        code="STUDENT", name="Student", is_system_role=True
    )
    lecturer_role = Role.objects.create(
        code="LECTURER", name="Lecturer", is_system_role=True
    )
    Permission.objects.create(code="courses.view", name="View", module="courses")
    Permission.objects.create(code="grades.manage", name="Grade", module="grades")
    return {"student": student_role, "lecturer": lecturer_role}


class TestRoleCRUD:
    url = "/api/v1/roles/"

    def test_requires_admin(self, api, student):
        api.force_authenticate(user=student)
        assert api.get(self.url).status_code == 403

    def test_staff_flag_without_role_permission_is_not_admin(self, api):
        staff_user = User.objects.create_user(
            email="staff@x.y",
            university_id="GU3",
            password="p",
            first_name="Staff",
            last_name="User",
            is_staff=True,
        )
        api.force_authenticate(user=staff_user)

        assert api.get(self.url).status_code == 403

    def test_role_view_permission_does_not_grant_role_creation(self, api):
        role = Role.objects.create(code="READ_ONLY", name="Read only")
        view_permission = Permission.objects.create(
            code="roles.view", name="View roles", module="roles"
        )
        RolePermission.objects.create(role=role, permission=view_permission)
        user = User.objects.create_user(
            email="viewer@x.y",
            university_id="GU4",
            password="p",
            first_name="Role",
            last_name="Viewer",
        )
        UserRole.objects.create(user=user, role=role, scope_type=RoleScope.GLOBAL)
        api.force_authenticate(user=user)

        assert api.get(self.url).status_code == 200
        assert api.post(
            self.url, {"code": "NEW_ROLE", "name": "New role"}, format="json"
        ).status_code == 403

    def test_academic_read_permission_does_not_grant_changes(self, api):
        role = Role.objects.create(code="ACADEMIC_READER", name="Academic reader")
        permission = Permission.objects.create(
            code="academics.view", name="View academics", module="academics"
        )
        RolePermission.objects.create(role=role, permission=permission)
        user = User.objects.create_user(
            email="academic-reader@x.y",
            university_id="GU8",
            password="p",
            first_name="Academic",
            last_name="Reader",
        )
        UserRole.objects.create(user=user, role=role, scope_type=RoleScope.GLOBAL)
        api.force_authenticate(user=user)

        assert api.get("/api/v1/faculties/").status_code == 200
        assert api.post(
            "/api/v1/faculties/",
            {"code": "SCI", "name": "Science"},
            format="json",
        ).status_code == 403

    def test_list(self, api, superuser, seeded_roles):
        api.force_authenticate(user=superuser)
        res = api.get(self.url)
        assert res.status_code == 200
        assert res.json()["success"] is True
        assert len(res.json()["data"]) == 2

    def test_create(self, api, superuser):
        api.force_authenticate(user=superuser)
        res = api.post(self.url, {"code": "dean", "name": "Dean"}, format="json")
        assert res.status_code == 201
        # code auto-uppercased
        assert res.json()["data"]["code"] == "DEAN"

    def test_delete_system_role_blocked(self, api, superuser, seeded_roles):
        api.force_authenticate(user=superuser)
        role_id = seeded_roles["student"].id
        res = api.delete(f"{self.url}{role_id}/")
        assert res.status_code == 400


class TestRolePermissions:
    def test_set_permissions(self, api, superuser, seeded_roles):
        api.force_authenticate(user=superuser)
        role = seeded_roles["lecturer"]
        perms = list(Permission.objects.all())
        res = api.put(
            f"/api/v1/roles/{role.id}/permissions/",
            {"permissionIds": [str(p.id) for p in perms]},
            format="json",
        )
        assert res.status_code == 200
        assert len(res.json()["data"]) == len(perms)

    def test_get_permissions(self, api, superuser, seeded_roles):
        api.force_authenticate(user=superuser)
        role = seeded_roles["lecturer"]
        p = Permission.objects.first()
        RolePermission.objects.create(role=role, permission=p)
        res = api.get(f"/api/v1/roles/{role.id}/permissions/")
        assert res.status_code == 200
        assert len(res.json()["data"]) == 1

    def test_manager_cannot_grant_permissions_they_do_not_hold(
        self, api, seeded_roles
    ):
        manager_role = Role.objects.create(code="ROLE_MANAGER", name="Role manager")
        manage_permission = Permission.objects.create(
            code="roles.manage_permissions",
            name="Manage role permissions",
            module="roles",
        )
        RolePermission.objects.create(role=manager_role, permission=manage_permission)
        manager = User.objects.create_user(
            email="manager@x.y",
            university_id="GU5",
            password="p",
            first_name="Role",
            last_name="Manager",
        )
        UserRole.objects.create(
            user=manager, role=manager_role, scope_type=RoleScope.GLOBAL
        )
        api.force_authenticate(user=manager)
        target = Role.objects.create(code="CUSTOM_TARGET", name="Custom target")
        course_permission = Permission.objects.get(code="courses.view")

        response = api.put(
            f"/api/v1/roles/{target.id}/permissions/",
            {"permissionIds": [str(course_permission.id)]},
            format="json",
        )

        assert response.status_code == 400
        assert not RolePermission.objects.filter(
            role=target, permission=course_permission
        ).exists()

    def test_only_super_admin_can_change_system_role_permissions(self, api, seeded_roles):
        manager_role = Role.objects.create(code="ROLE_MANAGER", name="Role manager")
        manage_permission = Permission.objects.create(
            code="roles.manage_permissions",
            name="Manage role permissions",
            module="roles",
        )
        RolePermission.objects.create(role=manager_role, permission=manage_permission)
        manager = User.objects.create_user(
            email="manager2@x.y",
            university_id="GU6",
            password="p",
            first_name="Role",
            last_name="Manager",
        )
        UserRole.objects.create(
            user=manager, role=manager_role, scope_type=RoleScope.GLOBAL
        )
        api.force_authenticate(user=manager)
        target = seeded_roles["lecturer"]
        existing_permission = Permission.objects.get(code="courses.view")
        RolePermission.objects.create(role=target, permission=existing_permission)

        response = api.put(
            f"/api/v1/roles/{target.id}/permissions/",
            {"permissionIds": []},
            format="json",
        )

        assert response.status_code == 400
        assert target.permissions.filter(id=existing_permission.id).exists()


class TestCalendarPermissions:
    url = "/api/v1/calendar-events/"

    def _payload(self):
        start = timezone.now() + timedelta(days=1)
        return {
            "title": "Staff meeting",
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=1)).isoformat(),
        }

    def test_staff_flag_does_not_grant_calendar_management(self, api):
        staff_user = User.objects.create_user(
            email="calendar-staff@x.y",
            university_id="GU10",
            password="p",
            first_name="Staff",
            last_name="Only",
            is_staff=True,
        )
        api.force_authenticate(user=staff_user)

        assert api.post(self.url, self._payload(), format="json").status_code == 403

    def test_calendar_permission_allows_personal_event_creation(self, api):
        role = Role.objects.create(code="CALENDAR_MANAGER", name="Calendar manager")
        permission = Permission.objects.create(
            code="calendar.manage", name="Manage calendar", module="calendar"
        )
        RolePermission.objects.create(role=role, permission=permission)
        user = User.objects.create_user(
            email="calendar-manager@x.y",
            university_id="GU11",
            password="p",
            first_name="Calendar",
            last_name="Manager",
            status="ACTIVE",
        )
        UserRole.objects.create(user=user, role=role, scope_type=RoleScope.GLOBAL)
        api.force_authenticate(user=user)

        response = api.post(self.url, self._payload(), format="json")

        assert response.status_code == 201


class TestContentImportPermissions:
    def test_staff_flag_does_not_grant_content_import(self, api):
        staff_user = User.objects.create_user(
            email="content-staff@x.y",
            university_id="GU12",
            password="p",
            first_name="Staff",
            last_name="Only",
            is_staff=True,
        )
        api.force_authenticate(user=staff_user)

        response = api.post(
            "/api/v1/content/import-url/",
            {"url": "https://example.com"},
            format="json",
        )

        assert response.status_code == 403


class TestAssignRole:
    def test_assign_global(self, api, superuser, student, seeded_roles):
        api.force_authenticate(user=superuser)
        res = api.post(
            f"/api/v1/users/{student.id}/assign-role/",
            {"roleId": str(seeded_roles["student"].id), "scopeType": "GLOBAL"},
            format="json",
        )
        assert res.status_code == 201
        student.refresh_from_db()
        assert "STUDENT" in student.get_role_codes()

    def test_assign_course_scope_requires_id(
        self, api, superuser, student, seeded_roles
    ):
        api.force_authenticate(user=superuser)
        res = api.post(
            f"/api/v1/users/{student.id}/assign-role/",
            {"roleId": str(seeded_roles["lecturer"].id), "scopeType": "COURSE"},
            format="json",
        )
        assert res.status_code == 400
        assert "courseofferingid" in str(res.json()["errors"]).lower()

    def test_revoke_role(self, api, superuser, student, seeded_roles):
        api.force_authenticate(user=superuser)
        assignment = UserRole.objects.create(
            user=student, role=seeded_roles["student"], scope_type=RoleScope.GLOBAL
        )
        res = api.delete(f"/api/v1/users/{student.id}/roles/{assignment.id}/")
        assert res.status_code == 200
        assert not UserRole.objects.filter(id=assignment.id).exists()

    def test_user_cannot_assign_role_with_unheld_permissions(
        self, api, student, seeded_roles
    ):
        assigner_role = Role.objects.create(code="ASSIGNER", name="Role assigner")
        assign_permission = Permission.objects.create(
            code="users.assign_role", name="Assign roles", module="users"
        )
        RolePermission.objects.create(role=assigner_role, permission=assign_permission)
        assigner = User.objects.create_user(
            email="assigner@x.y",
            university_id="GU7",
            password="p",
            first_name="Role",
            last_name="Assigner",
        )
        UserRole.objects.create(
            user=assigner, role=assigner_role, scope_type=RoleScope.GLOBAL
        )
        RolePermission.objects.create(
            role=seeded_roles["lecturer"],
            permission=Permission.objects.get(code="grades.manage"),
        )
        api.force_authenticate(user=assigner)

        response = api.post(
            f"/api/v1/users/{student.id}/assign-role/",
            {
                "roleId": str(seeded_roles["lecturer"].id),
                "scopeType": "GLOBAL",
            },
            format="json",
        )

        assert response.status_code == 400
        assert not UserRole.objects.filter(
            user=student, role=seeded_roles["lecturer"]
        ).exists()
