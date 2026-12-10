"""Shared access helpers for discussion endpoints."""

from apps.courses.models import (
    CourseEnrollment,
    CourseInstructor,
    EnrollmentStatus,
)


def can_moderate(user, offering) -> bool:
    """Global admins, scoped moderators, and permitted course instructors."""
    if user.is_superuser or user.has_global_role("SUPER_ADMIN", "UNIVERSITY_ADMIN"):
        return True
    if user.user_roles.filter(
        scope_type="COURSE",
        course_offering_id=offering.id,
        role__role_permissions__permission__code="discussions.moderate",
    ).exists():
        return True
    return user.has_global_permission_code(
        "discussions.moderate"
    ) and CourseInstructor.objects.filter(course_offering=offering, user=user).exists()


def can_participate(user, offering) -> bool:
    """Enrolled students and anyone who can moderate may read/post."""
    if can_moderate(user, offering):
        return True
    return CourseEnrollment.objects.filter(
        student=user,
        course_offering=offering,
        status=EnrollmentStatus.ACTIVE,
    ).exists()
