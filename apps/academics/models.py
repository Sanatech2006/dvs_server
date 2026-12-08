"""Academic domain models (courses, examinations, students) for DVS."""
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.models import TimeStampedModel


class CourseMaster(TimeStampedModel):
    """Master table of courses offered across departments, years, and semesters."""

    course_code = models.CharField(max_length=50, db_index=True)
    course_title = models.CharField(max_length=255)
    department_code = models.CharField(max_length=50, db_index=True)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    semester = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'course_master'
        ordering = ['course_code', 'department_code', 'year', 'semester']
        constraints = [
            models.UniqueConstraint(
                fields=['course_code', 'department_code', 'year', 'semester'],
                name='uq_course_code_dept_year_sem',
            ),
            models.UniqueConstraint(
                fields=['course_code', 'department_code'],
                condition=models.Q(year__isnull=True, semester__isnull=True),
                name='uq_course_code_dept_null_year_sem',
            ),
            models.UniqueConstraint(
                fields=['course_code', 'department_code', 'semester'],
                condition=models.Q(year__isnull=True, semester__isnull=False),
                name='uq_course_code_dept_null_year',
            ),
            models.UniqueConstraint(
                fields=['course_code', 'department_code', 'year'],
                condition=models.Q(year__isnull=False, semester__isnull=True),
                name='uq_course_code_dept_null_sem',
            ),
            models.CheckConstraint(
                condition=models.Q(year__isnull=True) | models.Q(year__gte=1),
                name='chk_course_year_gte_one',
            ),
            models.CheckConstraint(
                condition=models.Q(semester__isnull=True) | models.Q(semester__gte=1),
                name='chk_course_semester_gte_one',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.course_code} - {self.course_title}'


class Examination(TimeStampedModel):
    """Examination session window and lifecycle status."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        ACTIVE = 'ACTIVE', 'Active'
        COMPLETED = 'COMPLETED', 'Completed'

    examination_name = models.CharField(max_length=255)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )

    class Meta:
        db_table = 'examination'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F('start_date')),
                name='chk_examination_date_range',
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'End date must be on or after start date.'})

    def __str__(self) -> str:
        return f'{self.examination_name} ({self.status})'


class StudentMaster(TimeStampedModel):
    """Student registration record scoped to a course and packet."""

    register_number = models.CharField(max_length=50, db_index=True)
    course_code = models.CharField(max_length=50, db_index=True)
    packet = models.ForeignKey(
        'valuation.PacketMaster',
        to_field='packet_number',
        db_column='packet_number',
        on_delete=models.CASCADE,
        related_name='students',
    )

    class Meta:
        db_table = 'student_master'
        ordering = ['packet_id', 'register_number']
        indexes = [
            models.Index(fields=['course_code', 'packet'], name='idx_student_course_packet'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['register_number', 'packet'],
                name='uq_student_register_packet',
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if self.packet_id and self.course_code:
            packet_course_code = self.packet.course.course_code.strip().upper()
            if self.course_code.strip().upper() != packet_course_code:
                raise ValidationError({
                    'course_code': (
                        f"Course code '{self.course_code}' does not match "
                        f"Packet '{self.packet_id}' course '{self.packet.course.course_code}'."
                    ),
                })

    def __str__(self) -> str:
        return f'{self.register_number} - {self.course_code} ({self.packet_id})'
