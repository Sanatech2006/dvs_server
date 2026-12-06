"""Admin configuration for accounts."""
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import StaffManagement, StaffMaster, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    """Admin configuration for custom user accounts including role."""

    list_display = ('username', 'email', 'role', 'is_active', 'is_staff', 'is_superuser')
    list_filter = ('role', 'is_active', 'is_staff', 'is_superuser')
    fieldsets = UserAdmin.fieldsets + (
        ('DVS Role', {'fields': ('role',)}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ('DVS Role', {'fields': ('role',)}),
    )


@admin.register(StaffManagement)
class StaffManagementAdmin(admin.ModelAdmin):
    """Admin configuration for staff management profiles."""

    list_display = ('staff_id', 'staff_name', 'department', 'designation', 'user')
    search_fields = ('staff_id', 'staff_name', 'department', 'user__username')


@admin.register(StaffMaster)
class StaffMasterAdmin(admin.ModelAdmin):
    """Admin configuration for staff master records."""

    list_display = ('staff_id', 'staff_name', 'department_code', 'user', 'created_at')
    search_fields = ('staff_id', 'staff_name', 'department_code')
