"""Role-based DRF permission classes for DVS."""
from rest_framework.permissions import BasePermission


class IsAdminRole(BasePermission):
    """Allow access only to authenticated Admin users or superusers."""

    message = 'Administrator privileges are required for this action.'

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and (getattr(user, 'role', None) == 'ADMIN' or user.is_superuser)
        )


class IsExaminerRole(BasePermission):
    """Allow access only to authenticated Examiner users."""

    message = 'Examiner privileges are required for this action.'

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and getattr(user, 'role', None) == 'EXAMINER'
        )
