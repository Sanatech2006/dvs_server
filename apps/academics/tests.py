"""Tests for academic models (CourseMaster, Examination, StudentMaster)."""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase

from apps.valuation.models import PacketMaster, QuestionTemplateMaster

from .models import CourseMaster, Examination, StudentMaster


class AcademicModelsTests(TestCase):
    """Verify course_master, examination, and student_master constraints."""

    def test_course_code_is_indexed_and_not_unique(self):
        c1 = CourseMaster.objects.create(
            course_code='CS101',
            course_title='Programming Fundamentals',
            department_code='CSE',
            year=1,
            semester=1,
        )
        c2 = CourseMaster.objects.create(
            course_code='CS101',
            course_title='Programming Fundamentals (R2024)',
            department_code='IT',
            year=1,
            semester=1,
        )
        self.assertNotEqual(c1.id, c2.id)

    def test_examination_date_range_validation(self):
        exam = Examination(
            examination_name='Nov/Dec 2026',
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 1),
            status=Examination.Status.DRAFT,
        )
        with self.assertRaises(ValidationError):
            exam.full_clean()

        with self.assertRaises(IntegrityError):
            exam.save()

    def test_student_master_fk_to_packet_number_and_unique_pair(self):
        course = CourseMaster.objects.create(
            course_code='CS201',
            course_title='Data Structures',
            department_code='CSE',
            year=2,
            semester=3,
        )
        template = QuestionTemplateMaster.objects.create(
            template_name='75 Marks Pattern',
            total_marks=Decimal('75.00'),
        )
        packet1 = PacketMaster.objects.create(
            packet_number='PKT-2026-001',
            course=course,
            template=template,
            number_of_answer_scripts=25,
        )
        packet2 = PacketMaster.objects.create(
            packet_number='PKT-2026-002',
            course=course,
            template=template,
            number_of_answer_scripts=30,
        )

        s1 = StudentMaster.objects.create(
            register_number='REG001',
            course_code='CS201',
            packet=packet1,
        )
        s2 = StudentMaster.objects.create(
            register_number='REG001',
            course_code='CS201',
            packet=packet2,
        )
        self.assertEqual(s1.course_code, 'CS201')
        self.assertEqual(s1.packet_id, 'PKT-2026-001')
        self.assertEqual(s2.packet_id, 'PKT-2026-002')

        with self.assertRaises(IntegrityError):
            StudentMaster.objects.create(
                register_number='REG001',
                course_code='CS201',
                packet=packet1,
            )
