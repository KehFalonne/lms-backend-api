"""
RBAC business logic.

Views stay thin. All state-changing operations on roles, permissions, and
user-role assignments go through here.
"""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction

from apps.accounts.models import (
    Permission,
    Role,
    RolePermission,
    RoleScope,
    UserRole,
)

User = get_user_model()

# Roles that imply teaching duties — never assignable to student-profile users.
TEACHING_ROLE_CODES = {"LECTURER", "TEACHING_ASSISTANT"}

# Roles that do NOT qualify someone as university staff.
# Everyone else (admins, lecturers, HODs, deans, TAs, …) is a staff member.
_NON_STAFF_ROLE_CODES = {"STUDENT", "PARENT_GUARDIAN"}


class RBACError(Exception):
    def __init__(self, message: str, code: str = "rbac_error"):
        super().__init__(message)
        self.code = code


class RBACService:

    # ── Roles ────────────────────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def create_role(*, code: str, name: str, description: str = "") -> Role:
        code = code.strip().upper()
        if not code:
            raise RBACError("Role code is required.", code="invalid_code")
        if Role.objects.filter(code=code).exists():
            raise RBACError(f"Role '{code}' already exists.", code="duplicate_code")
        try:
            return Role.objects.create(code=code, name=name, description=description)
        except IntegrityError:
            raise RBACError("Role could not be created.", code="integrity_error")

    @staticmethod
    @transaction.atomic
    def update_role(*, role: Role, actor=None, **fields) -> Role:
        _ensure_system_role_manager(role, actor)
        allowed = {"name", "description"}
        for k, v in fields.items():
            if k in allowed:
                setattr(role, k, v)
        role.save()
        return role

    @staticmethod
    @transaction.atomic
    def delete_role(*, role: Role) -> None:
        if role.is_system_role:
            raise RBACError("System roles cannot be deleted.", code="system_role")
        if role.user_roles.exists():
            raise RBACError(
                "Roles assigned to users cannot be deleted.",
                code="role_in_use",
            )
        role.delete()

    @staticmethod
    @transaction.atomic
    def set_role_permissions(
        *, role: Role, permission_ids: list, actor=None
    ) -> Role:
        """
        Replace the role's permission set with `permission_ids`.
        Idempotent — safe to call with the same list twice.
        """
        _ensure_system_role_manager(role, actor)
        permissions = Permission.objects.filter(id__in=permission_ids)
        found_ids = {p.id for p in permissions}
        missing = set(permission_ids) - found_ids
        if missing:
            raise RBACError(
                f"Unknown permission IDs: {', '.join(str(i) for i in missing)}",
                code="unknown_permission",
            )

        if actor and not actor.is_superuser:
            grantable = set(
                RolePermission.objects.filter(
                    role__user_roles__user=actor,
                    role__user_roles__scope_type=RoleScope.GLOBAL,
                ).values_list("permission__code", flat=True)
            )
            requested = {permission.code for permission in permissions}
            if not requested.issubset(grantable):
                raise RBACError(
                    "You cannot grant permissions you do not hold.",
                    code="permission_escalation",
                )

        RolePermission.objects.filter(role=role).exclude(
            permission_id__in=permission_ids
        ).delete()

        existing = set(
            RolePermission.objects.filter(role=role).values_list(
                "permission_id", flat=True
            )
        )
        # Individual create (not bulk_create) so the audit signal fires
        # for every permission grant.
        for p in permissions:
            if p.id not in existing:
                RolePermission.objects.create(role=role, permission=p)
        return role

    # ── User-role assignments ────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def assign_role(
        *,
        user,
        role_id,
        scope_type: str = RoleScope.GLOBAL,
        faculty_id=None,
        department_id=None,
        course_offering_id=None,
        assigned_by=None,
    ) -> UserRole:
        try:
            role = Role.objects.get(pk=role_id)
        except Role.DoesNotExist:
            raise RBACError("Role not found.", code="role_not_found")

        if role.code == "SUPER_ADMIN" and assigned_by and not assigned_by.is_superuser:
            raise RBACError(
                "Only a superuser can assign the SUPER_ADMIN role.",
                code="super_admin_assignment",
            )

        if assigned_by and not assigned_by.is_superuser:
            grantable = set(
                RolePermission.objects.filter(
                    role__user_roles__user=assigned_by,
                    role__user_roles__scope_type=RoleScope.GLOBAL,
                ).values_list("permission__code", flat=True)
            )
            target_permissions = set(
                role.permissions.values_list("code", flat=True)
            )
            if not target_permissions.issubset(grantable):
                raise RBACError(
                    "You cannot assign a role with permissions you do not hold.",
                    code="permission_escalation",
                )

        if role.code in TEACHING_ROLE_CODES:
            from apps.accounts.models import StudentProfile

            if StudentProfile.objects.filter(user_id=user.pk).exists():
                raise RBACError(
                    "Students cannot be assigned teaching roles.",
                    code="teaching_role_for_student",
                )

        assignment = UserRole(
            user=user,
            role=role,
            scope_type=scope_type,
            faculty_id=faculty_id,
            department_id=department_id,
            course_offering_id=course_offering_id,
            assigned_by=assigned_by,
        )

        try:
            assignment.full_clean()
        except DjangoValidationError as exc:
            raise RBACError(str(exc.message_dict), code="validation_error")

        try:
            assignment.save()
        except IntegrityError:
            raise RBACError(
                "This role is already assigned with the same scope.",
                code="duplicate_assignment",
            )

        # Invalidate cached role list on the user instance
        if hasattr(user, "_role_codes_cache"):
            del user._role_codes_cache
        if hasattr(user, "_permission_codes_cache"):
            del user._permission_codes_cache

        # Auto-promote to staff when a staff-qualifying role is assigned
        if role.code not in _NON_STAFF_ROLE_CODES:
            _ensure_staff(user)

        return assignment

    @staticmethod
    @transaction.atomic
    def revoke_role(*, user, assignment_id, revoked_by=None) -> None:
        try:
            assignment = UserRole.objects.get(pk=assignment_id, user=user)
        except UserRole.DoesNotExist:
            raise RBACError("Assignment not found.", code="assignment_not_found")
        if assignment.role.code == "SUPER_ADMIN" and revoked_by and not revoked_by.is_superuser:
            raise RBACError(
                "Only a superuser can revoke the SUPER_ADMIN role.",
                code="super_admin_assignment",
            )
        if revoked_by and not revoked_by.is_superuser:
            grantable = set(
                RolePermission.objects.filter(
                    role__user_roles__user=revoked_by,
                    role__user_roles__scope_type=RoleScope.GLOBAL,
                ).values_list("permission__code", flat=True)
            )
            target_permissions = set(
                assignment.role.permissions.values_list("code", flat=True)
            )
            if not target_permissions.issubset(grantable):
                raise RBACError(
                    "You cannot revoke a role with permissions you do not hold.",
                    code="permission_escalation",
                )
        assignment.delete()

        if hasattr(user, "_role_codes_cache"):
            del user._role_codes_cache
        if hasattr(user, "_permission_codes_cache"):
            del user._permission_codes_cache

        # Demote from staff if no staff-qualifying roles remain and no
        # StaffProfile exists (the profile is the canonical "is employee"
        # record — if it exists, keep is_staff=True).
        _sync_staff_flag(user)



# ── Staff-flag helpers ───────────────────────────────────────────────

def _ensure_system_role_manager(role: Role, actor) -> None:
    if role.is_system_role and not (
        actor and (actor.is_superuser or actor.has_global_role("SUPER_ADMIN"))
    ):
        raise RBACError(
            "Only a super administrator can modify a system role.",
            code="system_role",
        )

def _has_staff_qualifying_roles(user) -> bool:
    """True when the user holds at least one role that is not STUDENT or PARENT_GUARDIAN."""
    return (
        UserRole.objects.filter(user=user)
        .exclude(role__code__in=_NON_STAFF_ROLE_CODES)
        .exists()
    )


def _ensure_staff(user) -> None:
    """
    Guarantee the user is marked as staff and has a StaffProfile.

    Called after a staff-qualifying role is assigned so the frontend
    workspace logic (which checks both ``is_staff`` and ``staffProfile``)
    works consistently.
    """
    from apps.accounts.models import StaffProfile
    from apps.accounts.utils.identifiers import generate_staff_number

    changed = False
    if not user.is_staff:
        user.is_staff = True
        changed = True

    if changed:
        user.save(update_fields=["is_staff", "updated_at"])

    # Create a StaffProfile if one does not exist yet.
    if not StaffProfile.objects.filter(user=user).exists():
        StaffProfile.objects.create(
            user=user,
            staff_number=generate_staff_number(),
        )


def _sync_staff_flag(user) -> None:
    """
    After a role is revoked, unset ``is_staff`` if the user no longer
    qualifies.  A user stays staff if they still have a staff-qualifying
    role **or** a StaffProfile (which represents formal employment).
    """
    from apps.accounts.models import StaffProfile

    if _has_staff_qualifying_roles(user):
        return  # still has staff roles — nothing to do

    has_profile = StaffProfile.objects.filter(user=user).exists()
    if has_profile:
        return  # StaffProfile is the canonical "employee" record

    if user.is_staff:
        user.is_staff = False
        user.save(update_fields=["is_staff", "updated_at"])
