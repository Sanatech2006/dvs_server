"""Tests for valuation models, constraints, and Course Question Paper / Answer Key APIs."""
import io
import shutil
import tempfile
from datetime import date
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from pypdf import PdfWriter
from rest_framework import status
from rest_framework.test import APITestCase

from apps.academics.models import CourseMaster, Examination, StudentMaster
from apps.accounts.models import StaffMaster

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
            total_marks=75,
        )
        self.q1 = QuestionTemplateDetail.objects.create(
            template=self.template,
            question_number='Q1',
            category=QuestionTemplateDetail.Category.LOT,
            marks_per_question=2,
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
                    marks_per_question=5,
                    display_order=2,
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                QuestionTemplateDetail.objects.create(
                    template=self.template,
                    question_number='Q2',
                    category=QuestionTemplateDetail.Category.MOT,
                    marks_per_question=0,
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
            marks_obtained=1,
        )
        mark.full_clean()
        self.assertIsInstance(mark.marks_obtained, int)

        over_mark = StudentMark(
            answer_script=self.script,
            template_detail=self.q1,
            marks_obtained=3,
        )
        with self.assertRaises(ValidationError):
            over_mark.full_clean()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StudentMark.objects.create(
                    answer_script=self.script,
                    template_detail=self.q1,
                    marks_obtained=-1,
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                StudentMark.objects.create(
                    answer_script=self.script,
                    template_detail=self.q1,
                    marks_obtained=2,
                )

    def test_evaluation_summary_and_audit_log(self):
        now = timezone.now()
        summary = EvaluationSummary.objects.create(
            answer_script=self.script,
            lot_total=20,
            mot_total=30,
            hot_total=15,
            grand_total=65,
            submitted_at=now,
        )
        self.assertEqual(summary.grand_total, 65)
        self.assertIsInstance(summary.grand_total, int)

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


class ValuationWholeNumberMigrationTests(TransactionTestCase):
    """Verify migration 0003 safely converts existing decimal marks to whole integers."""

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

    def test_decimal_marks_migrate_to_whole_integers(self):
        executor = MigrationExecutor(connection)
        migrate_from = [
            ('valuation', '0002_script_assignments_and_upload_metadata'),
            ('academics', '0004_course_constraints_and_student_index'),
        ]
        migrate_to = [
            ('valuation', '0003_alter_evaluationsummary_grand_total_and_more'),
            ('academics', '0004_course_constraints_and_student_index'),
        ]

        executor.migrate(migrate_from)
        old_apps = executor.loader.project_state(migrate_from).apps

        CourseMaster = old_apps.get_model('academics', 'CourseMaster')
        StudentMaster = old_apps.get_model('academics', 'StudentMaster')
        QuestionTemplateMaster = old_apps.get_model('valuation', 'QuestionTemplateMaster')
        QuestionTemplateDetail = old_apps.get_model('valuation', 'QuestionTemplateDetail')
        PacketMaster = old_apps.get_model('valuation', 'PacketMaster')
        AnswerScriptUpload = old_apps.get_model('valuation', 'AnswerScriptUpload')
        StudentMark = old_apps.get_model('valuation', 'StudentMark')
        EvaluationSummary = old_apps.get_model('valuation', 'EvaluationSummary')

        from decimal import Decimal

        course = CourseMaster.objects.create(
            course_code='CS401',
            course_title='Algorithms',
            department_code='CSE',
            year=2,
            semester=4,
        )
        tpl = QuestionTemplateMaster.objects.create(
            template_name='Legacy Decimal Template',
            total_marks=Decimal('10.00'),
        )
        q1 = QuestionTemplateDetail.objects.create(
            template=tpl,
            question_number='Q1',
            category='LOT',
            marks_per_question=Decimal('5.00'),
            display_order=1,
        )
        q2 = QuestionTemplateDetail.objects.create(
            template=tpl,
            question_number='Q2',
            category='HOT',
            marks_per_question=Decimal('5.00'),
            display_order=2,
        )
        pkt = PacketMaster.objects.create(
            packet_number='PKT-MIG-01',
            course=course,
            template=tpl,
            number_of_answer_scripts=1,
        )
        stu = StudentMaster.objects.create(
            register_number='24CS101',
            course_code='CS401',
            packet=pkt,
        )
        script = AnswerScriptUpload.objects.create(
            packet=pkt,
            student=stu,
            answer_script_pdf='answer_scripts/2026/12/24CS101.pdf',
        )
        StudentMark.objects.create(
            answer_script=script,
            template_detail=q1,
            marks_obtained=Decimal('1.00'),
        )
        StudentMark.objects.create(
            answer_script=script,
            template_detail=q2,
            marks_obtained=Decimal('4.50'),
        )
        EvaluationSummary.objects.create(
            answer_script=script,
            lot_total=Decimal('1.00'),
            mot_total=Decimal('0.00'),
            hot_total=Decimal('4.50'),
            grand_total=Decimal('5.50'),
        )

        executor = MigrationExecutor(connection)
        executor.migrate(migrate_to)
        new_apps = executor.loader.project_state(migrate_to).apps

        NewTpl = new_apps.get_model('valuation', 'QuestionTemplateMaster')
        NewDetail = new_apps.get_model('valuation', 'QuestionTemplateDetail')
        NewMark = new_apps.get_model('valuation', 'StudentMark')
        NewSummary = new_apps.get_model('valuation', 'EvaluationSummary')

        migrated_tpl = NewTpl.objects.get(pk=tpl.pk)
        self.assertIs(type(migrated_tpl.total_marks), int)
        self.assertEqual(migrated_tpl.total_marks, 10)

        migrated_q1 = NewDetail.objects.get(pk=q1.pk)
        self.assertIs(type(migrated_q1.marks_per_question), int)
        self.assertEqual(migrated_q1.marks_per_question, 5)

        m1 = NewMark.objects.get(answer_script_id=script.pk, template_detail_id=q1.pk)
        m2 = NewMark.objects.get(answer_script_id=script.pk, template_detail_id=q2.pk)
        self.assertEqual(m1.marks_obtained, 1)
        self.assertEqual(m2.marks_obtained, 5)

        migrated_summary = NewSummary.objects.get(answer_script_id=script.pk)
        self.assertEqual(migrated_summary.lot_total, 1)
        self.assertEqual(migrated_summary.mot_total, 0)
        self.assertEqual(migrated_summary.hot_total, 5)
        self.assertEqual(migrated_summary.grand_total, 6)


def _valid_pdf_file(filename: str, pages: int = 1) -> SimpleUploadedFile:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return SimpleUploadedFile(filename, buf.getvalue(), content_type='application/pdf')


class CourseQuestionMaterialWorkflowTests(APITestCase):
    """End-to-end API, storage, and authorization tests for Question Paper & Answer Key management."""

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
            username='admin_qp',
            password='pw',
            role=User.Role.ADMIN,
        )
        self.examiner_a = User.objects.create_user(
            username='STF-A',
            password='pw',
            role=User.Role.EXAMINER,
        )
        self.staff_a = StaffMaster.objects.create(
            user=self.examiner_a,
            staff_id='STF-A',
            staff_name='Examiner Alpha',
            department_code='CSE',
            password='pw',
        )
        self.examiner_b = User.objects.create_user(
            username='STF-B',
            password='pw',
            role=User.Role.EXAMINER,
        )
        self.staff_b = StaffMaster.objects.create(
            user=self.examiner_b,
            staff_id='STF-B',
            staff_name='Examiner Beta',
            department_code='CSE',
            password='pw',
        )

        self.course1 = CourseMaster.objects.create(
            course_code='CS301',
            course_title='Database Management Systems',
            department_code='CSE',
            year=2,
            semester=4,
        )
        self.course2 = CourseMaster.objects.create(
            course_code='CS302',
            course_title='Operating Systems',
            department_code='CSE',
            year=2,
            semester=4,
        )
        self.course3 = CourseMaster.objects.create(
            course_code='CS303',
            course_title='Computer Networks',
            department_code='CSE',
            year=3,
            semester=5,
        )
        self.template = QuestionTemplateMaster.objects.create(
            template_name='UG Pattern',
            total_marks=75,
        )
        self.pkt1a = PacketMaster.objects.create(
            packet_number='PKT-CS301-01',
            course=self.course1,
            template=self.template,
            number_of_answer_scripts=10,
        )
        self.pkt1b = PacketMaster.objects.create(
            packet_number='PKT-CS301-02',
            course=self.course1,
            template=self.template,
            number_of_answer_scripts=10,
        )
        self.pkt2 = PacketMaster.objects.create(
            packet_number='PKT-CS302-01',
            course=self.course2,
            template=self.template,
            number_of_answer_scripts=10,
        )
        self.pkt3 = PacketMaster.objects.create(
            packet_number='PKT-CS303-01',
            course=self.course3,
            template=self.template,
            number_of_answer_scripts=10,
        )

        self.stu1 = StudentMaster.objects.create(register_number='24CS001', course_code='CS301', packet=self.pkt1a)
        self.stu1_b = StudentMaster.objects.create(register_number='24CS002', course_code='CS301', packet=self.pkt1b)
        self.stu2 = StudentMaster.objects.create(register_number='24CS003', course_code='CS302', packet=self.pkt2)
        self.stu3 = StudentMaster.objects.create(register_number='24CS004', course_code='CS303', packet=self.pkt3)

        self.script1 = AnswerScriptUpload.objects.create(
            packet=self.pkt1a,
            student=self.stu1,
            answer_script_pdf=_valid_pdf_file('24CS001.pdf'),
        )
        self.script1_b = AnswerScriptUpload.objects.create(
            packet=self.pkt1b,
            student=self.stu1_b,
            answer_script_pdf=_valid_pdf_file('24CS002.pdf'),
        )
        self.script2 = AnswerScriptUpload.objects.create(
            packet=self.pkt2,
            student=self.stu2,
            answer_script_pdf=_valid_pdf_file('24CS003.pdf'),
        )
        self.script3 = AnswerScriptUpload.objects.create(
            packet=self.pkt3,
            student=self.stu3,
            answer_script_pdf=_valid_pdf_file('24CS004.pdf'),
        )

        # Assign CS301 (across 2 packets) and CS302 (partial uploads) to Examiner A
        self.assign_a_1 = ExaminerAssignment.objects.create(
            answer_script=self.script1,
            packet=self.pkt1a,
            staff=self.staff_a,
            examiner=self.examiner_a,
            assigned_by=self.admin,
            is_active=True,
        )
        ExaminerAssignment.objects.create(
            answer_script=self.script1_b,
            packet=self.pkt1b,
            staff=self.staff_a,
            examiner=self.examiner_a,
            assigned_by=self.admin,
            is_active=True,
        )
        ExaminerAssignment.objects.create(
            answer_script=self.script2,
            packet=self.pkt2,
            staff=self.staff_a,
            examiner=self.examiner_a,
            assigned_by=self.admin,
            is_active=True,
        )
        # Assign CS303 only to Examiner B
        ExaminerAssignment.objects.create(
            answer_script=self.script3,
            packet=self.pkt3,
            staff=self.staff_b,
            examiner=self.examiner_b,
            assigned_by=self.admin,
            is_active=True,
        )

    def test_admin_independent_upload_replace_delete_and_validation(self):
        self.client.force_authenticate(user=self.admin)

        # Reject invalid non-PDF upload without persisting record or file
        bad_file = SimpleUploadedFile('notes.txt', b'not a pdf', content_type='text/plain')
        bad_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {'course': self.course1.id, 'question_paper': bad_file},
            format='multipart',
        )
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(CourseQuestionMaterial.objects.filter(course=self.course1).exists())

        # Upload Question Paper only first
        qp_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {'course': self.course1.id, 'question_paper': _valid_pdf_file('CS301_QP_v1.pdf')},
            format='multipart',
        )
        self.assertEqual(qp_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(qp_res.data['upload_status'], 'PARTIAL')
        self.assertTrue(qp_res.data['has_question_paper'])
        self.assertFalse(qp_res.data['has_answer_key'])
        self.assertEqual(qp_res.data['question_paper']['filename'], 'CS301_QP_v1.pdf')
        self.assertGreater(qp_res.data['question_paper']['file_size_bytes'], 0)
        self.assertEqual(qp_res.data['question_paper']['uploaded_by_username'], 'admin_qp')
        self.assertIsNotNone(qp_res.data['question_paper']['uploaded_at'])

        material = CourseQuestionMaterial.objects.get(course=self.course1)
        old_qp_path = Path(material.question_paper_file.path)
        self.assertTrue(old_qp_path.exists())

        # Upload Answer Key independently (keeps existing QP)
        key_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {'course': self.course1.id, 'answer_key': _valid_pdf_file('CS301_KEY_v1.pdf')},
            format='multipart',
        )
        self.assertEqual(key_res.status_code, status.HTTP_200_OK)
        self.assertEqual(key_res.data['upload_status'], 'COMPLETE')
        self.assertEqual(key_res.data['question_paper']['filename'], 'CS301_QP_v1.pdf')
        self.assertEqual(key_res.data['answer_key']['filename'], 'CS301_KEY_v1.pdf')

        # Replace Question Paper independently and confirm old file removed on commit
        with self.captureOnCommitCallbacks(execute=True):
            rep_res = self.client.patch(
                f'/api/v1/valuation/course-materials/{material.id}/',
                {'question_paper': _valid_pdf_file('CS301_QP_v2.pdf', pages=2)},
                format='multipart',
            )
        self.assertEqual(rep_res.status_code, status.HTTP_200_OK)
        self.assertEqual(rep_res.data['question_paper']['filename'], 'CS301_QP_v2.pdf')
        self.assertEqual(rep_res.data['answer_key']['filename'], 'CS301_KEY_v1.pdf')
        self.assertFalse(old_qp_path.exists())

        material.refresh_from_db()
        new_qp_path = Path(material.question_paper_file.path)
        key_path = Path(material.answer_key_file.path)
        self.assertTrue(new_qp_path.exists())
        self.assertTrue(key_path.exists())

        # Course deletion is protected while materials (and packets) exist
        del_course_res = self.client.delete(f'/api/v1/academics/courses/{self.course1.id}/')
        self.assertEqual(del_course_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('question paper / answer key', del_course_res.data['detail'].lower())

        # Course with ONLY materials (no packets) is also protected with clear error
        lonely_course = CourseMaster.objects.create(
            course_code='CS399',
            course_title='Special Topics',
            department_code='CSE',
        )
        lonely_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {'course': lonely_course.id, 'question_paper': _valid_pdf_file('CS399_QP.pdf')},
            format='multipart',
        )
        self.assertEqual(lonely_res.status_code, status.HTTP_201_CREATED)
        del_lonely = self.client.delete(f'/api/v1/academics/courses/{lonely_course.id}/')
        self.assertEqual(del_lonely.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('question paper or answer key', del_lonely.data['detail'].lower())

        # Admin list filtering works across upload_status and search
        complete_list = self.client.get(
            '/api/v1/valuation/course-materials/',
            {'upload_status': 'COMPLETE', 'search': 'CS301'},
        )
        self.assertEqual(complete_list.status_code, status.HTTP_200_OK)
        self.assertEqual(complete_list.data['count'], 1)
        self.assertEqual(complete_list.data['results'][0]['course_code'], 'CS301')

        # Delete entire material record cleans up file & DB row
        lonely_mat_id = lonely_res.data['material_id']
        lonely_mat = CourseQuestionMaterial.objects.get(pk=lonely_mat_id)
        lonely_path = Path(lonely_mat.question_paper_file.path)
        self.assertTrue(lonely_path.exists())
        with self.captureOnCommitCallbacks(execute=True):
            del_all = self.client.delete(f'/api/v1/valuation/course-materials/{lonely_mat_id}/')
        self.assertEqual(del_all.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(lonely_path.exists())
        self.assertFalse(CourseQuestionMaterial.objects.filter(pk=lonely_mat_id).exists())

        # Delete Question Paper only; Answer Key and DB row remain
        with self.captureOnCommitCallbacks(execute=True):
            del_qp_res = self.client.delete(
                f'/api/v1/valuation/course-materials/{material.id}/files/question_paper/'
            )
        self.assertEqual(del_qp_res.status_code, status.HTTP_200_OK)
        self.assertFalse(del_qp_res.data['material_deleted'])
        self.assertFalse(new_qp_path.exists())
        self.assertTrue(key_path.exists())

        # Delete remaining Answer Key; material row is removed automatically
        with self.captureOnCommitCallbacks(execute=True):
            del_key_res = self.client.delete(
                f'/api/v1/valuation/course-materials/{material.id}/files/answer_key/'
            )
        self.assertEqual(del_key_res.status_code, status.HTTP_200_OK)
        self.assertTrue(del_key_res.data['material_deleted'])
        self.assertFalse(key_path.exists())
        self.assertFalse(CourseQuestionMaterial.objects.filter(course=self.course1).exists())

    def test_examiner_course_filtering_and_strict_authorization(self):
        # Admin uploads both files for CS301, QP only for CS302, both files for CS303
        self.client.force_authenticate(user=self.admin)
        c1_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {
                'course': self.course1.id,
                'question_paper': _valid_pdf_file('CS301_QP.pdf'),
                'answer_key': _valid_pdf_file('CS301_KEY.pdf'),
            },
            format='multipart',
        )
        c2_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {
                'course': self.course2.id,
                'question_paper': _valid_pdf_file('CS302_QP.pdf'),
            },
            format='multipart',
        )
        c3_res = self.client.post(
            '/api/v1/valuation/course-materials/',
            {
                'course': self.course3.id,
                'question_paper': _valid_pdf_file('CS303_QP.pdf'),
                'answer_key': _valid_pdf_file('CS303_KEY.pdf'),
            },
            format='multipart',
        )
        mat1_id = c1_res.data['material_id']
        mat2_id = c2_res.data['material_id']
        mat3_id = c3_res.data['material_id']

        # Unauthenticated requests are blocked
        self.client.force_authenticate(user=None)
        self.assertEqual(
            self.client.get('/api/v1/valuation/examiner/course-materials/').status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/valuation/course-materials/{mat1_id}/files/question_paper/').status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        # Examiner A sees CS301 (deduplicated across 2 packets) and CS302 (partial), NOT CS303
        self.client.force_authenticate(user=self.examiner_a)
        list_res = self.client.get('/api/v1/valuation/examiner/course-materials/')
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        self.assertEqual(list_res.data['count'], 2)
        by_code = {item['course_code']: item for item in list_res.data['results']}
        self.assertEqual(set(by_code.keys()), {'CS301', 'CS302'})
        self.assertEqual(by_code['CS301']['assigned_scripts_count'], 2)
        self.assertEqual(by_code['CS301']['upload_status'], 'COMPLETE')
        self.assertEqual(by_code['CS302']['upload_status'], 'PARTIAL')
        self.assertIsNotNone(by_code['CS302']['question_paper'])
        self.assertIsNone(by_code['CS302']['answer_key'])

        # Examiner A can view inline and download assigned CS301 files
        view_qp = self.client.get(
            f'/api/v1/valuation/course-materials/{mat1_id}/files/question_paper/'
        )
        self.assertEqual(view_qp.status_code, status.HTTP_200_OK)
        self.assertIn('inline;', view_qp['Content-Disposition'])
        self.assertEqual(view_qp['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(view_qp['Cache-Control'], 'private, no-store')
        qp_bytes = b''.join(view_qp.streaming_content)
        self.assertTrue(qp_bytes.startswith(b'%PDF-'))
        for closer in getattr(view_qp, '_resource_closers', []):
            closer()

        dl_key = self.client.get(
            f'/api/v1/valuation/course-materials/{mat1_id}/files/answer_key/?download=1'
        )
        self.assertEqual(dl_key.status_code, status.HTTP_200_OK)
        self.assertIn('attachment;', dl_key['Content-Disposition'])
        key_bytes = b''.join(dl_key.streaming_content)
        self.assertTrue(key_bytes.startswith(b'%PDF-'))
        for closer in getattr(dl_key, '_resource_closers', []):
            closer()

        # Requesting an un-uploaded file for an assigned course returns 404
        missing_key = self.client.get(
            f'/api/v1/valuation/course-materials/{mat2_id}/files/answer_key/'
        )
        self.assertEqual(missing_key.status_code, status.HTTP_404_NOT_FOUND)

        # Examiner A cannot access unassigned CS303 files (IDOR blocked with 403)
        forbidden_res = self.client.get(
            f'/api/v1/valuation/course-materials/{mat3_id}/files/question_paper/'
        )
        self.assertEqual(forbidden_res.status_code, status.HTTP_403_FORBIDDEN)

        # Examiner A cannot upload or delete course materials
        self.assertEqual(
            self.client.post(
                '/api/v1/valuation/course-materials/',
                {'course': self.course1.id, 'question_paper': _valid_pdf_file('hack.pdf')},
                format='multipart',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.delete(
                f'/api/v1/valuation/course-materials/{mat1_id}/files/question_paper/'
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Deactivating all assignments for CS302 revokes Examiner A's access immediately
        ExaminerAssignment.objects.filter(
            packet__course=self.course2,
            staff=self.staff_a,
        ).update(is_active=False)
        refreshed = self.client.get('/api/v1/valuation/examiner/course-materials/')
        self.assertEqual([r['course_code'] for r in refreshed.data['results']], ['CS301'])
        self.assertEqual(
            self.client.get(
                f'/api/v1/valuation/course-materials/{mat2_id}/files/question_paper/'
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
