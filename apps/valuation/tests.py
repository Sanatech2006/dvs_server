"""Tests for valuation models and constraints."""
import shutil
import tempfile
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.academics.models import CourseMaster, Examination, StudentMaster
from apps.accounts.models import StaffMaster

from .models import (
    AnswerScriptUpload,
    AuditLog,
    EvaluationSummary,
    ExaminerAssignment,
    PacketMaster,
    QuestionTemplateDetail,
    QuestionTemplateMaster,
    StudentMark,
)

User = get_user_model()


class ValuationModelsTests(TestCase):
    """Verify valuation workflow tables, foreign keys, and constraints."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_dir = tempfile.mkdtemp()
        cls._override = override_settings(MEDIA_ROOT=cls._media_dir)
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        shutil.rmtree(cls._media_dir, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin_user',
            password='pw',
            role=User.Role.ADMIN,
        )
        self.examiner = User.objects.create_user(
            username='examiner_user',
            password='pw',
            role=User.Role.EXAMINER,
        )
        self.examiner_staff = StaffMaster.objects.create(
            user=self.examiner,
            staff_id='STF-EX01',
            staff_name='Examiner User',
            department_code='CSE',
            password='hashed-password',
        )
        self.second_examiner = StaffMaster.objects.create(
            staff_id='STF-EX02',
            staff_name='Second Examiner',
            department_code='CSE',
            password='hashed-password',
        )
        self.course = CourseMaster.objects.create(
            course_code='CS301',
            course_title='Database Systems',
            department_code='CSE',
            year=2,
            semester=4,
        )
        self.exam = Examination.objects.create(
            examination_name='End Sem Dec 2026',
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 20),
            status=Examination.Status.ACTIVE,
        )
        self.template = QuestionTemplateMaster.objects.create(
            template_name='UG 75 Marks',
            description='Standard pattern',
            total_marks=Decimal('75.00'),
        )
        self.q1 = QuestionTemplateDetail.objects.create(
            template=self.template,
            question_number='Q1',
            category=QuestionTemplateDetail.Category.LOT,
            marks_per_question=Decimal('2.00'),
            display_order=1,
            is_compulsory=True,
        )
        self.packet = PacketMaster.objects.create(
            packet_number='PKT-CS301-01',
            examination=self.exam,
            course=self.course,
            template=self.template,
            number_of_answer_scripts=10,
        )
        self.student = StudentMaster.objects.create(
            register_number='24CS001',
            course_code='CS301',
            packet=self.packet,
        )
        self.script = AnswerScriptUpload.objects.create(
            packet=self.packet,
            student=self.student,
            answer_script_pdf=SimpleUploadedFile('24CS001.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
        )

    def test_template_detail_constraints(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                QuestionTemplateDetail.objects.create(
                    template=self.template,
                    question_number='Q1',
                    category=QuestionTemplateDetail.Category.MOT,
                    marks_per_question=Decimal('5.00'),
                    display_order=2,
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                QuestionTemplateDetail.objects.create(
                    template=self.template,
                    question_number='Q2',
                    category=QuestionTemplateDetail.Category.MOT,
                    marks_per_question=Decimal('0.00'),
                    display_order=2,
                )

    def test_packet_scripts_check_constraint(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PacketMaster.objects.create(
                    packet_number='PKT-INVALID',
                    course=self.course,
                    template=self.template,
                    number_of_answer_scripts=0,
                )

    def test_examiner_assignment_supports_splitting_packet_and_history(self):
        student2 = StudentMaster.objects.create(
            register_number='24CS002',
            course_code='CS301',
            packet=self.packet,
        )
        script2 = AnswerScriptUpload.objects.create(
            packet=self.packet,
            student=student2,
            answer_script_pdf=SimpleUploadedFile('24CS002.pdf', b'%PDF-1.4 test 2', content_type='application/pdf'),
        )

        # Split same packet across two examiners
        a1 = ExaminerAssignment.objects.create(
            answer_script=self.script,
            packet=self.packet,
            staff=self.examiner_staff,
            examiner=self.examiner,
            assigned_by=self.admin,
            is_active=True,
        )
        a2 = ExaminerAssignment.objects.create(
            answer_script=script2,
            packet=self.packet,
            staff=self.second_examiner,
            assigned_by=self.admin,
            is_active=True,
        )
        self.assertEqual(a1.packet, self.packet)
        self.assertEqual(a2.packet, self.packet)

        # Prevent duplicate active assignment on the same answer_script
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ExaminerAssignment.objects.create(
                    answer_script=self.script,
                    packet=self.packet,
                    staff=self.second_examiner,
                    is_active=True,
                )

        # Deactivating allows preserving history and creating a new active assignment
        a1.is_active = False
        a1.unassigned_at = timezone.now()
        a1.save()
        a1_reassigned = ExaminerAssignment.objects.create(
            answer_script=self.script,
            packet=self.packet,
            staff=self.second_examiner,
            is_active=True,
        )
        self.assertTrue(a1_reassigned.is_active)
        self.assertEqual(self.script.assignments.count(), 2)

    def test_student_mark_bounds_and_uniqueness(self):
        mark = StudentMark.objects.create(
            answer_script=self.script,
            template_detail=self.q1,
            marks_obtained=Decimal('1.50'),
        )
        mark.full_clean()

        over_mark = StudentMark(
            answer_script=self.script,
            template_detail=self.q1,
            marks_obtained=Decimal('2.50'),
        )
        with self.assertRaises(ValidationError):
            over_mark.full_clean()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StudentMark.objects.create(
                    answer_script=self.script,
                    template_detail=self.q1,
                    marks_obtained=Decimal('-0.50'),
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StudentMark.objects.create(
                    answer_script=self.script,
                    template_detail=self.q1,
                    marks_obtained=Decimal('2.00'),
                )

    def test_evaluation_summary_and_audit_log(self):
        now = timezone.now()
        summary = EvaluationSummary.objects.create(
            answer_script=self.script,
            lot_total=Decimal('20.00'),
            mot_total=Decimal('30.00'),
            hot_total=Decimal('15.00'),
            grand_total=Decimal('65.00'),
            submitted_at=now,
        )
        self.assertEqual(summary.grand_total, Decimal('65.00'))

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EvaluationSummary.objects.create(answer_script=self.script)

        log = AuditLog.objects.create(
            answer_script=self.script,
            performed_by=self.examiner,
            action=AuditLog.Action.SUBMITTED,
            remarks='Initial evaluation submitted.',
        )
        self.assertEqual(log.answer_script, self.script)
