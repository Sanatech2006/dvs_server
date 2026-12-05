"""Valuation domain models (templates, packets, assignments, marks, audits) for DVS."""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel


class QuestionTemplateMaster(TimeStampedModel):
    """Master definition of a question paper marking pattern."""

    template_name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True, default='')
    total_marks = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'question_template_master'

    def __str__(self) -> str:
        return f'{self.template_name} ({self.total_marks})'


class QuestionTemplateDetail(models.Model):
    """Individual question slot within a question template."""

    class Category(models.TextChoices):
        LOT = 'LOT', 'Lower Order Thinking'
        MOT = 'MOT', 'Medium Order Thinking'
        HOT = 'HOT', 'Higher Order Thinking'

    template = models.ForeignKey(
        QuestionTemplateMaster,
        on_delete=models.CASCADE,
        related_name='details',
    )
    question_number = models.CharField(max_length=20)
    category = models.CharField(max_length=10, choices=Category.choices)
    marks_per_question = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    display_order = models.PositiveIntegerField()
    is_compulsory = models.BooleanField(default=True)

    class Meta:
        db_table = 'question_template_detail'
        ordering = ['display_order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['template', 'question_number'],
                name='uq_template_question_number',
            ),
            models.CheckConstraint(
                condition=models.Q(marks_per_question__gt=Decimal('0.00')),
                name='chk_template_detail_marks_gt_zero',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.template.template_name} - {self.question_number} ({self.category})'


class PacketMaster(TimeStampedModel):
    """Answer script packet grouping a course, examination, and marking template."""

    packet_number = models.CharField(max_length=50, unique=True)
    examination = models.ForeignKey(
        'academics.Examination',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='packets',
    )
    course = models.ForeignKey(
        'academics.CourseMaster',
        on_delete=models.PROTECT,
        related_name='packets',
    )
    template = models.ForeignKey(
        QuestionTemplateMaster,
        on_delete=models.PROTECT,
        related_name='packets',
    )
    number_of_answer_scripts = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
    )

    class Meta:
        db_table = 'packet_master'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(number_of_answer_scripts__gte=1),
                name='chk_packet_scripts_gte_one',
            ),
        ]

    def __str__(self) -> str:
        return self.packet_number


class ExaminerAssignment(TimeStampedModel):
    """Assignment of a packet to an examiner user."""

    packet = models.OneToOneField(
        PacketMaster,
        on_delete=models.CASCADE,
        related_name='examiner_assignment',
    )
    examiner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='examiner_assignments',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_packets',
    )
    assigned_date = models.DateField(default=timezone.localdate)

    class Meta:
        db_table = 'examiner_assignment'

    def __str__(self) -> str:
        return f'{self.packet.packet_number} -> {self.examiner.username}'


class AnswerScriptUpload(TimeStampedModel):
    """Uploaded student answer script PDF and its evaluation lifecycle status."""

    class EvaluationStatus(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
        SUBMITTED = 'SUBMITTED', 'Submitted'

    packet = models.ForeignKey(
        PacketMaster,
        on_delete=models.CASCADE,
        related_name='answer_scripts',
    )
    student = models.ForeignKey(
        'academics.StudentMaster',
        on_delete=models.CASCADE,
        related_name='answer_scripts',
    )
    answer_script_pdf = models.FileField(
        upload_to='answer_scripts/%Y/%m/',
        validators=[FileExtensionValidator(allowed_extensions=['pdf'])],
    )
    evaluation_status = models.CharField(
        max_length=20,
        choices=EvaluationStatus.choices,
        default=EvaluationStatus.PENDING,
        db_index=True,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'answer_script_upload'
        constraints = [
            models.UniqueConstraint(
                fields=['packet', 'student'],
                name='uq_answer_script_packet_student',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.packet.packet_number} - {self.student.register_number} ({self.evaluation_status})'


class StudentMark(models.Model):
    """Per-question marks awarded on an answer script."""

    answer_script = models.ForeignKey(
        AnswerScriptUpload,
        on_delete=models.CASCADE,
        related_name='marks',
    )
    template_detail = models.ForeignKey(
        QuestionTemplateDetail,
        on_delete=models.PROTECT,
        related_name='student_marks',
    )
    marks_obtained = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    entered_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'student_mark'
        constraints = [
            models.UniqueConstraint(
                fields=['answer_script', 'template_detail'],
                name='uq_student_mark_script_detail',
            ),
            models.CheckConstraint(
                condition=models.Q(marks_obtained__gte=Decimal('0.00')),
                name='chk_student_mark_non_negative',
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if (
            self.marks_obtained is not None
            and self.template_detail_id is not None
            and self.marks_obtained > self.template_detail.marks_per_question
        ):
            raise ValidationError({
                'marks_obtained': (
                    f'Marks obtained ({self.marks_obtained}) cannot exceed '
                    f'maximum marks ({self.template_detail.marks_per_question}).'
                ),
            })

    def __str__(self) -> str:
        return f'{self.answer_script_id} - {self.template_detail.question_number}: {self.marks_obtained}'


class EvaluationSummary(models.Model):
    """Aggregated LOT/MOT/HOT and grand totals for an answer script."""

    answer_script = models.OneToOneField(
        AnswerScriptUpload,
        on_delete=models.CASCADE,
        related_name='evaluation_summary',
    )
    lot_total = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    mot_total = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    hot_total = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    grand_total = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    submitted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'evaluation_summary'

    def __str__(self) -> str:
        return f'Summary({self.answer_script_id}): {self.grand_total}'


class AuditLog(models.Model):
    """Audit trail of evaluation actions performed on an answer script."""

    class Action(models.TextChoices):
        DRAFT_SAVED = 'DRAFT_SAVED', 'Draft Saved'
        SUBMITTED = 'SUBMITTED', 'Submitted'
        REOPENED = 'REOPENED', 'Reopened'
        MARKS_UPDATED = 'MARKS_UPDATED', 'Marks Updated'

    answer_script = models.ForeignKey(
        AnswerScriptUpload,
        on_delete=models.CASCADE,
        related_name='audit_logs',
    )
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    action = models.CharField(max_length=20, choices=Action.choices, db_index=True)
    remarks = models.TextField(blank=True, default='')
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'audit_log'
        ordering = ['-timestamp', '-id']

    def __str__(self) -> str:
        return f'{self.answer_script_id} - {self.action} @ {self.timestamp}'
