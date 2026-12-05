"""Admin configuration for academic models."""
from django.contrib import admin

from .models import CourseMaster, Examination, StudentMaster


@admin.register(CourseMaster)
class CourseMasterAdmin(admin.ModelAdmin):
    """Admin configuration for courses."""

    list_display = ('course_code', 'course_title', 'department_code', 'year', 'semester')
    list_filter = ('department_code', 'year', 'semester')
    search_fields = ('course_code', 'course_title', 'department_code')


@admin.register(Examination)
class ExaminationAdmin(admin.ModelAdmin):
    """Admin configuration for examinations."""

    list_display = ('examination_name', 'start_date', 'end_date', 'status')
    list_filter = ('status',)
    search_fields = ('examination_name',)


@admin.register(StudentMaster)
class StudentMasterAdmin(admin.ModelAdmin):
    """Admin configuration for students."""

    list_display = ('register_number', 'course_code', 'packet')
    list_filter = ('course_code',)
    search_fields = ('register_number', 'course_code', 'packet__packet_number')
