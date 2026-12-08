"""Admin configuration for valuation models."""
from django.contrib import admin

from .models import (
    AnswerScriptUpload,
    AuditLog,
    CourseQuestionMaterial,
    EvaluationSummary,
    ExaminerAssignment,
    PacketMaster,
    QuestionTemplateDetail,
    QuestionTemplateMaster,
    StudentMark,
)


@admin.register(QuestionTemplateMaster)
class QuestionTemplateMasterAdmin(admin.ModelAdmin):
    """Admin configuration for question templates."""

    list_display = ('template_name', 'total_marks', 'is_active', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('template_name',)


@admin.register(QuestionTemplateDetail)
class QuestionTemplateDetailAdmin(admin.ModelAdmin):
    """Admin configuration for question template details."""

    list_display = (
        'template',
        'question_number',
        'category',
        'marks_per_question',
        'display_order',
        'is_compulsory',
    )
    list_filter = ('category', 'is_compulsory')
    search_fields = ('template__template_name', 'question_number')


@admin.register(PacketMaster)
class PacketMasterAdmin(admin.ModelAdmin):
    """Admin configuration for packets."""

    list_display = ('packet_number', 'examination', 'course', 'template', 'number_of_answer_scripts')
    search_fields = ('packet_number', 'course__course_code')


@admin.register(ExaminerAssignment)
class ExaminerAssignmentAdmin(admin.ModelAdmin):
    """Admin configuration for examiner script assignments."""

    list_display = ('answer_script', 'packet', 'staff', 'examiner', 'assignment_mode', 'is_active', 'assigned_date')
    list_filter = ('is_active', 'assignment_mode')
    search_fields = ('packet__packet_number', 'answer_script__student__register_number', 'staff__staff_id', 'staff__staff_name')


@admin.register(AnswerScriptUpload)
class AnswerScriptUploadAdmin(admin.ModelAdmin):
    """Admin configuration for uploaded answer scripts."""

    list_display = ('packet', 'student', 'evaluation_status', 'submitted_at')
    list_filter = ('evaluation_status',)
    search_fields = ('packet__packet_number', 'student__register_number')


@admin.register(StudentMark)
class StudentMarkAdmin(admin.ModelAdmin):
    """Admin configuration for per-question student marks."""

    list_display = ('answer_script', 'template_detail', 'marks_obtained', 'entered_at')


@admin.register(EvaluationSummary)
class EvaluationSummaryAdmin(admin.ModelAdmin):
    """Admin configuration for evaluation summaries."""

    list_display = ('answer_script', 'lot_total', 'mot_total', 'hot_total', 'grand_total', 'submitted_at')


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Admin configuration for evaluation audit logs."""

    list_display = ('answer_script', 'action', 'performed_by', 'timestamp')
    list_filter = ('action',)
    search_fields = ('answer_script__packet__packet_number', 'performed_by__username')


@admin.register(CourseQuestionMaterial)
class CourseQuestionMaterialAdmin(admin.ModelAdmin):
    """Admin configuration for per-course Question Paper and Answer Key uploads."""

    list_display = (
        'course',
        'question_paper_original_filename',
        'question_paper_uploaded_at',
        'answer_key_original_filename',
        'answer_key_uploaded_at',
    )
    search_fields = ('course__course_code', 'course__course_title', 'course__department_code')
