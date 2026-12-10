"""
Course-scope permission classes (per backend doc Â§11 and Â§19).

Checks `CourseInstructor` assignments first (real teaching roles), falling
back to GLOBAL UserRole scope for admins.
"""

from rest_framework.permissions import BasePermission

from .models import CourseInstructor


def has_global_staff_role(user) -> bool:
    return user.has_global_role("SUPER_ADMIN", "UNIVERSITY_ADMIN")


def _offering_id_from(obj):
    """Resolve the CourseOffering PK from an offering, module, or content obj."""
    if hasattr(obj, "course_offering_id"):
        return obj.course_offering_id
    if hasattr(obj, "course_module") and hasattr(
        obj.course_module, "course_offering_id"
    ):
        return obj.course_module.course_offering_id
    return getattr(obj, "id", None)


def has_course_scope_permission(user, offering_id, *codes):
    return user.user_roles.filter(
        scope_type="COURSE",
        course_offering_id=offering_id,
        role__role_permissions__permission__code__in=codes,
    ).exists()


class CanManageCourseContent(BasePermission):
    """
    Object-level: user must be an instructor for this offering with
    `can_manage_content=True`, OR a superuser/staff member, OR a global staff role.
    """

    message = "You are not an instructor for this course."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser:
            return True

        offering_id = _offering_id_from(obj)
        if not offering_id:
            return False

        required_codes = _required_course_permissions(request, view)
        if not required_codes:
            return False

        if has_course_scope_permission(user, offering_id, *required_codes):
            return True

        if not user.has_global_permission_code(*required_codes):
            return False
        if has_global_staff_role(user):
            return True

        # Instructor with content permission
        return CourseInstructor.objects.filter(
            course_offering_id=offering_id,
            user=user,
            can_manage_content=True,
        ).exists()


class IsCourseInstructor(BasePermission):
    """Object-level: user is any instructor (any role) for the offering, or an admin."""

    message = "You are not an instructor for this course."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser or has_global_staff_role(user):
            return True
        offering_id = _offering_id_from(obj)
        if not offering_id:
            return False
        return CourseInstructor.objects.filter(
            course_offering_id=offering_id, user=user
        ).exists()


class CanGradeCourse(BasePermission):
    """Object-level: instructor with `can_grade=True`, or an admin."""

    message = "You cannot grade this course."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser or has_global_staff_role(user):
            return True
        offering_id = _offering_id_from(obj)
        if not offering_id:
            return False
        scoped_permission = has_course_scope_permission(
            user, offering_id, "grades.manage", "assignments.grade"
        )
        if scoped_permission:
            return True
        return user.has_global_permission_code(
            "grades.manage", "assignments.grade"
        ) and CourseInstructor.objects.filter(
            course_offering_id=offering_id, user=user, can_grade=True
        ).exists()


class IsEnrolledStudent(BasePermission):
    """Object-level: student is actively enrolled in the offering."""

    message = "You are not enrolled in this course."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser:
            return True
        offering_id = _offering_id_from(obj)
        if not offering_id:
            return False

        from .models import CourseEnrollment, EnrollmentStatus

        return CourseEnrollment.objects.filter(
            course_offering_id=offering_id,
            student=user,
            status=EnrollmentStatus.ACTIVE,
        ).exists()


def _required_course_permissions(request, view):
    if view is None:
        return None
    by_method = getattr(view, "course_permission_codes_by_method", {})
    required = by_method.get(request.method.upper())
    if required is not None:
        return required
    return getattr(view, "required_course_permissions", None)
