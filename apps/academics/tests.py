"""Tests for academic models (CourseMaster, Examination, StudentMaster) and Course APIs."""
import io
from datetime import date

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase
from openpyxl import Workbook, load_workbook
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User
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
            total_marks=75,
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

    def test_course_optional_year_and_semester_constraints(self):
        c_none = CourseMaster.objects.create(
            course_code='CS401',
            course_title='Compiler Design',
            department_code='CSE',
        )
        self.assertIsNone(c_none.year)
        self.assertIsNone(c_none.semester)

        # Partial unique constraints still prevent exact duplicate null combinations
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CourseMaster.objects.create(
                    course_code='CS401',
                    course_title='Compiler Design Dup',
                    department_code='CSE',
                )

        c_only_sem = CourseMaster.objects.create(
            course_code='CS401',
            course_title='Compiler Design Sem 5',
            department_code='CSE',
            semester=5,
        )
        self.assertIsNone(c_only_sem.year)
        self.assertEqual(c_only_sem.semester, 5)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CourseMaster.objects.create(
                    course_code='CS401',
                    course_title='Compiler Design Sem 5 Dup',
                    department_code='CSE',
                    semester=5,
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CourseMaster.objects.create(
                    course_code='CS402',
                    course_title='Invalid Zero Year',
                    department_code='CSE',
                    year=0,
                )


def _excel_bytes(headers: list[str], rows: list[list[object]]) -> SimpleUploadedFile:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return SimpleUploadedFile(
        'courses.xlsx',
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


class CourseOptionalYearSemesterAPITests(APITestCase):
    """Verify Course CRUD, Excel import, packets, and reports with optional year and semester."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin_course_test',
            password='Password@123',
            role=User.Role.ADMIN,
        )
        self.client.force_authenticate(user=self.admin)

    def test_course_create_update_without_year_and_semester(self):
        # Create omitting year and semester
        res_omit = self.client.post(
            '/api/v1/academics/courses/',
            {
                'course_code': 'cs501',
                'course_title': 'Cloud Computing',
                'department_code': 'cse',
            },
            format='json',
        )
        self.assertEqual(res_omit.status_code, status.HTTP_201_CREATED, res_omit.data)
        self.assertIsNone(res_omit.data['year'])
        self.assertIsNone(res_omit.data['semester'])
        course_id = res_omit.data['id']

        # Duplicate omitting year and semester is rejected
        res_dup = self.client.post(
            '/api/v1/academics/courses/',
            {
                'course_code': 'CS501',
                'course_title': 'Cloud Computing Duplicate',
                'department_code': 'CSE',
            },
            format='json',
        )
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)

        # Create with explicit empty strings
        res_blank = self.client.post(
            '/api/v1/academics/courses/',
            {
                'course_code': 'CS502',
                'course_title': 'Distributed Systems',
                'department_code': 'CSE',
                'year': '',
                'semester': '',
            },
            format='json',
        )
        self.assertEqual(res_blank.status_code, status.HTTP_201_CREATED, res_blank.data)
        self.assertIsNone(res_blank.data['year'])
        self.assertIsNone(res_blank.data['semester'])

        # Reject invalid zero even when optional
        res_zero = self.client.post(
            '/api/v1/academics/courses/',
            {
                'course_code': 'CS503',
                'course_title': 'Invalid Zero',
                'department_code': 'CSE',
                'year': 0,
            },
            format='json',
        )
        self.assertEqual(res_zero.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('year', res_zero.data)

        # PATCH title without year/semester succeeds and leaves them null
        patch_title = self.client.patch(
            f'/api/v1/academics/courses/{course_id}/',
            {'course_title': 'Cloud Computing v2'},
            format='json',
        )
        self.assertEqual(patch_title.status_code, status.HTTP_200_OK, patch_title.data)
        self.assertEqual(patch_title.data['course_title'], 'Cloud Computing v2')
        self.assertIsNone(patch_title.data['year'])

        # PATCH setting year and semester, then PATCH partial title retains them
        patch_set = self.client.patch(
            f'/api/v1/academics/courses/{course_id}/',
            {'year': 3, 'semester': 5},
            format='json',
        )
        self.assertEqual(patch_set.status_code, status.HTTP_200_OK, patch_set.data)
        self.assertEqual(patch_set.data['year'], 3)
        self.assertEqual(patch_set.data['semester'], 5)

        patch_keep = self.client.patch(
            f'/api/v1/academics/courses/{course_id}/',
            {'course_title': 'Cloud Computing v3'},
            format='json',
        )
        self.assertEqual(patch_keep.status_code, status.HTTP_200_OK, patch_keep.data)
        self.assertEqual(patch_keep.data['year'], 3)
        self.assertEqual(patch_keep.data['semester'], 5)

        # Clear year & semester via PATCH null / ''
        patch_clear = self.client.patch(
            f'/api/v1/academics/courses/{course_id}/',
            {'year': None, 'semester': ''},
            format='json',
        )
        self.assertEqual(patch_clear.status_code, status.HTTP_200_OK, patch_clear.data)
        self.assertIsNone(patch_clear.data['year'])
        self.assertIsNone(patch_clear.data['semester'])

        # Full PUT without year & semester succeeds
        put_res = self.client.put(
            f'/api/v1/academics/courses/{course_id}/',
            {
                'course_code': 'CS501',
                'course_title': 'Cloud Computing PUT',
                'department_code': 'CSE',
            },
            format='json',
        )
        self.assertEqual(put_res.status_code, status.HTTP_200_OK, put_res.data)
        self.assertIsNone(put_res.data['year'])
        self.assertIsNone(put_res.data['semester'])

    def test_course_excel_import_packets_and_reports_with_optional_fields(self):
        # Template reports year & semester as Required = No
        tpl_res = self.client.get('/api/v1/academics/courses/template/')
        self.assertEqual(tpl_res.status_code, status.HTTP_200_OK)
        tpl_wb = load_workbook(io.BytesIO(tpl_res.content))
        instr_ws = tpl_wb['Instructions']
        req_by_col = {
            row[0]: row[1]
            for row in instr_ws.iter_rows(min_row=2, values_only=True)
        }
        self.assertEqual(req_by_col['year'], 'No')
        self.assertEqual(req_by_col['semester'], 'No')

        # Excel with blank year/semester cells + one invalid zero year
        excel_blank_cells = _excel_bytes(
            ['course_code', 'course_title', 'department_code', 'year', 'semester'],
            [
                ['AI101', 'AI Foundations', 'CSE', None, None],
                ['AI102', 'Machine Learning', 'CSE', 3, None],
                ['AI103', 'Bad Zero Year', 'CSE', 0, 1],
            ],
        )
        imp_res = self.client.post('/api/v1/academics/courses/bulk-import/', {'file': excel_blank_cells})
        self.assertEqual(imp_res.status_code, status.HTTP_201_CREATED, imp_res.data)
        self.assertEqual(imp_res.data['imported_count'], 2)
        self.assertEqual(imp_res.data['rejected_count'], 1)

        # Excel completely omitting year and semester columns
        excel_no_cols = _excel_bytes(
            ['course_code', 'course_title', 'department_code'],
            [['AI104', 'Deep Learning', 'CSE']],
        )
        imp_no_cols = self.client.post('/api/v1/academics/courses/bulk-import/', {'file': excel_no_cols})
        self.assertEqual(imp_no_cols.status_code, status.HTTP_201_CREATED, imp_no_cols.data)
        self.assertEqual(imp_no_cols.data['imported_count'], 1)
        ai101 = CourseMaster.objects.get(course_code='AI101')
        self.assertIsNone(ai101.year)
        self.assertIsNone(ai101.semester)

        # Packet serializer & reports export handle optional year/semester cleanly
        template = QuestionTemplateMaster.objects.create(template_name='Optional Test Pattern', total_marks=50)
        pkt_res = self.client.post(
            '/api/v1/valuation/packets/',
            {
                'packet_number': 'PKT-AI-01',
                'course': ai101.id,
                'template': template.id,
                'number_of_answer_scripts': 10,
            },
            format='json',
        )
        self.assertEqual(pkt_res.status_code, status.HTTP_201_CREATED, pkt_res.data)
        self.assertIsNone(pkt_res.data['year'])
        self.assertIsNone(pkt_res.data['semester'])

        rep_overview = self.client.get('/api/v1/reports/overview/')
        self.assertEqual(rep_overview.status_code, status.HTTP_200_OK)
        ai_row = next(r for r in rep_overview.data['course_details'] if r['course_code'] == 'AI101')
        self.assertIsNone(ai_row['year'])
        self.assertIsNone(ai_row['semester'])

        rep_export = self.client.get('/api/v1/reports/export/')
        self.assertEqual(rep_export.status_code, status.HTTP_200_OK)
        rep_wb = load_workbook(io.BytesIO(rep_export.content))
        course_ws = rep_wb['Course Details']
        row_by_code = {row[0]: row for row in course_ws.iter_rows(min_row=2, values_only=True)}
        self.assertEqual(row_by_code['AI101'][3], '-')
        self.assertEqual(row_by_code['AI101'][4], '-')
