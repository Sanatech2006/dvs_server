"""Comprehensive end-to-end API tests covering seeding, Excel imports, PDF uploads, assignments, evaluation, and reports."""
import io
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from openpyxl import Workbook, load_workbook
from pypdf import PdfWriter
from rest_framework import status
from rest_framework.test import APITestCase

from apps.academics.models import CourseMaster, StudentMaster
from apps.accounts.models import StaffMaster
from apps.valuation.models import (
    AnswerScriptUpload,
    AuditLog,
    ExaminerAssignment,
    PacketMaster,
    QuestionTemplateDetail,
    QuestionTemplateMaster,
)

User = get_user_model()


def _make_pdf_bytes(label: str = 'Test Answer Script') -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_excel_upload(filename: str, headers: list[str], rows: list[list]) -> SimpleUploadedFile:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return SimpleUploadedFile(
        filename,
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


class EndToEndWorkflowTests(APITestCase):
    """Test complete DVS API workflows end-to-end."""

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

    def _login(self, username: str, password: str) -> str:
        res = self.client.post('/api/v1/auth/token/', {'username': username, 'password': password}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        return res.data['access']

    def test_seed_users_idempotency_and_rbac(self):
        call_command('seed_users')
        call_command('seed_users')

        self.assertEqual(User.objects.count(), 2)
        admin_user = User.objects.get(username='admin')
        examiner_user = User.objects.get(username='examiner')
        self.assertEqual(admin_user.role, User.Role.ADMIN)
        self.assertEqual(examiner_user.role, User.Role.EXAMINER)
        self.assertTrue(admin_user.check_password('jmc'))
        self.assertTrue(examiner_user.check_password('jmc'))
        self.assertNotEqual(admin_user.password, 'jmc')

        examiner_token = self._login('examiner', 'jmc')
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {examiner_token}')
        res = self.client.get('/api/v1/auth/staff/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

        me_res = self.client.get('/api/v1/auth/me/')
        self.assertEqual(me_res.status_code, status.HTTP_200_OK)
        self.assertEqual(me_res.data['role'], 'EXAMINER')

    def test_full_dvs_workflow_excel_pdf_assignment_evaluation_and_reports(self):
        call_command('seed_users')
        admin_token = self._login('admin', 'jmc')
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {admin_token}')

        # 1. Templates download checks (Staff, Course, Student)
        for url in (
            '/api/v1/auth/staff/template/',
            '/api/v1/academics/courses/template/',
            '/api/v1/academics/students/template/',
        ):
            tpl_res = self.client.get(url)
            self.assertEqual(tpl_res.status_code, status.HTTP_200_OK)
            wb = load_workbook(io.BytesIO(tpl_res.content))
            self.assertGreaterEqual(len(wb.sheetnames), 2)

        # 2. Staff manual create + Excel preview & import (with duplicate & invalid rejection)
        res_staff = self.client.post(
            '/api/v1/auth/staff/',
            {
                'staff_id': 'STF001',
                'staff_name': 'Dr. Priya Nair',
                'department_code': 'CSE',
                'password': 'pass123',
            },
            format='json',
        )
        self.assertEqual(res_staff.status_code, status.HTTP_201_CREATED, res_staff.data)
        self.assertTrue(StaffMaster.objects.get(staff_id='STF001').password.startswith('pbkdf2_'))

        staff_excel = _make_excel_upload(
            'staff.xlsx',
            ['staff_id', 'staff_name', 'department_code', 'password'],
            [
                ['STF002', 'Prof. Karthik', 'CSE', 'pw123'],
                ['STF003', 'Dr. Meena', 'ECE', 'pw123'],
                ['STF001', 'Duplicate Existing', 'CSE', 'pw123'],  # duplicate DB
                ['STF002', 'Duplicate Batch', 'CSE', 'pw123'],     # duplicate file
                ['', 'Missing ID', 'CSE', 'pw123'],                # invalid empty
            ],
        )
        prev_staff = self.client.post('/api/v1/auth/staff/bulk-preview/', {'file': staff_excel})
        self.assertEqual(prev_staff.status_code, status.HTTP_200_OK, prev_staff.data)
        self.assertEqual(prev_staff.data['valid_count'], 2)
        self.assertEqual(prev_staff.data['invalid_count'], 3)

        staff_excel.seek(0)
        imp_staff = self.client.post('/api/v1/auth/staff/bulk-import/', {'file': staff_excel})
        self.assertEqual(imp_staff.status_code, status.HTTP_201_CREATED, imp_staff.data)
        self.assertEqual(imp_staff.data['imported_count'], 2)
        self.assertEqual(imp_staff.data['rejected_count'], 3)
        self.assertEqual(StaffMaster.objects.count(), 3)

        # 3. Course bulk import + validation
        course_excel = _make_excel_upload(
            'courses.xlsx',
            ['course_code', 'course_title', 'department_code', 'year', 'semester'],
            [
                ['CS301', 'Database Systems', 'CSE', 2, 4],
                ['EC201', 'Digital Signals', 'ECE', 2, 3],
                ['CS301', 'Database Systems', 'CSE', 2, 4],  # duplicate in batch
                ['CS999', 'Bad Year', 'CSE', 0, 1],          # invalid year
            ],
        )
        imp_course = self.client.post('/api/v1/academics/courses/bulk-import/', {'file': course_excel})
        self.assertEqual(imp_course.status_code, status.HTTP_201_CREATED, imp_course.data)
        self.assertEqual(imp_course.data['imported_count'], 2)
        self.assertEqual(imp_course.data['rejected_count'], 2)
        cs301 = CourseMaster.objects.get(course_code='CS301')
        ec201 = CourseMaster.objects.get(course_code='EC201')

        # 4. Question Template + Packets (reject decimal marks, accept whole numbers)
        bad_tpl = self.client.post(
            '/api/v1/valuation/templates/',
            {
                'template_name': 'Bad Decimal Pattern',
                'total_marks': '50.00',
                'details': [
                    {'question_number': 'Q1', 'category': 'LOT', 'marks_per_question': '20.5', 'display_order': 1, 'is_compulsory': True},
                ],
            },
            format='json',
        )
        self.assertEqual(bad_tpl.status_code, status.HTTP_400_BAD_REQUEST)

        tpl_res = self.client.post(
            '/api/v1/valuation/templates/',
            {
                'template_name': '50 Marks Pattern',
                'total_marks': 50,
                'details': [
                    {'question_number': 'Q1', 'category': 'LOT', 'marks_per_question': 20, 'display_order': 1, 'is_compulsory': True},
                    {'question_number': 'Q2', 'category': 'HOT', 'marks_per_question': 30, 'display_order': 2, 'is_compulsory': True},
                ],
            },
            format='json',
        )
        self.assertEqual(tpl_res.status_code, status.HTTP_201_CREATED, tpl_res.data)
        self.assertIs(type(tpl_res.data['total_marks']), int)
        self.assertEqual(tpl_res.data['total_marks'], 50)
        self.assertIs(type(tpl_res.data['details'][0]['marks_per_question']), int)
        self.assertEqual(tpl_res.data['details'][0]['marks_per_question'], 20)
        tpl_id = tpl_res.data['id']

        pkt1 = PacketMaster.objects.create(
            packet_number='PKT-CS-01',
            course=cs301,
            template_id=tpl_id,
            number_of_answer_scripts=3,
        )
        pkt2 = PacketMaster.objects.create(
            packet_number='PKT-CS-02',
            course=cs301,
            template_id=tpl_id,
            number_of_answer_scripts=1,
        )
        pkt_ece = PacketMaster.objects.create(
            packet_number='PKT-EC-01',
            course=ec201,
            template_id=tpl_id,
            number_of_answer_scripts=1,
        )

        # 5. Student Excel Import (FK validation, course mismatch, duplicate, capacity)
        student_excel = _make_excel_upload(
            'students.xlsx',
            ['register_number', 'course_code', 'packet_number'],
            [
                ['24CS001', 'CS301', 'PKT-CS-01'],
                ['24CS002', 'CS301', 'PKT-CS-01'],
                ['24CS003', 'CS301', 'PKT-CS-01'],
                ['24CS004', 'CS301', 'PKT-CS-02'],
                ['24EC001', 'EC201', 'PKT-EC-01'],
                ['24CS999', 'CS301', 'PKT-UNKNOWN'],  # invalid FK packet
                ['24CS998', 'EC201', 'PKT-CS-01'],    # course mismatch + capacity
                ['24CS001', 'CS301', 'PKT-CS-01'],    # duplicate
            ],
        )
        imp_stu = self.client.post('/api/v1/academics/students/bulk-import/', {'file': student_excel})
        self.assertEqual(imp_stu.status_code, status.HTTP_201_CREATED, imp_stu.data)
        self.assertEqual(imp_stu.data['imported_count'], 5)
        self.assertEqual(imp_stu.data['rejected_count'], 3)

        # 6. Answer Script Upload Preview & Validation
        valid_pdf = _make_pdf_bytes()
        pdf_1 = SimpleUploadedFile('24CS001.pdf', valid_pdf, content_type='application/pdf')
        pdf_2 = SimpleUploadedFile('24CS002.pdf', valid_pdf, content_type='application/pdf')
        pdf_other_pkt = SimpleUploadedFile('24CS004.pdf', valid_pdf, content_type='application/pdf')
        pdf_missing_stu = SimpleUploadedFile('NOSTUDENT.pdf', valid_pdf, content_type='application/pdf')
        pdf_fake = SimpleUploadedFile('24CS003.pdf', b'Not actually a PDF file', content_type='application/pdf')

        prev_scripts = self.client.post(
            '/api/v1/valuation/scripts/preview/',
            {
                'packet_id': pkt1.id,
                'mode': 'BULK',
                'files': [pdf_1, pdf_2, pdf_other_pkt, pdf_missing_stu, pdf_fake],
            },
        )
        self.assertEqual(prev_scripts.status_code, status.HTTP_200_OK, prev_scripts.data)
        self.assertEqual(prev_scripts.data['valid_count'], 2)
        self.assertEqual(prev_scripts.data['invalid_count'], 3)
        self.assertTrue(prev_scripts.data['count_mismatch'])
        self.assertIn('24CS003', prev_scripts.data['missing_scripts'])

        rows_by_file = {r['filename']: r for r in prev_scripts.data['rows']}
        self.assertIn('does not belong to Packet Number PKT-CS-01', rows_by_file['24CS004.pdf']['error_message'])
        self.assertIn('does not exist in Student Master', rows_by_file['NOSTUDENT.pdf']['error_message'])
        self.assertIn('Invalid PDF file', rows_by_file['24CS003.pdf']['error_message'])

        # Ensure zero files were written to disk during preview
        self.assertEqual(AnswerScriptUpload.objects.count(), 0)
        self.assertEqual(list(Path(self._media_dir).rglob('*.pdf')), [])

        # Confirm Bulk Upload: only valid files (24CS001.pdf & 24CS002.pdf) saved; invalid rejected
        for f in (pdf_1, pdf_2, pdf_other_pkt, pdf_missing_stu, pdf_fake):
            f.seek(0)
        up_res = self.client.post(
            '/api/v1/valuation/scripts/upload/',
            {
                'packet_id': pkt1.id,
                'mode': 'BULK',
                'files': [pdf_1, pdf_2, pdf_other_pkt, pdf_missing_stu, pdf_fake],
            },
        )
        self.assertEqual(up_res.status_code, status.HTTP_201_CREATED, up_res.data)
        self.assertEqual(up_res.data['uploaded_count'], 2)
        self.assertEqual(up_res.data['rejected_count'], 3)
        self.assertEqual(AnswerScriptUpload.objects.count(), 2)
        self.assertEqual(len(list(Path(self._media_dir).rglob('*.pdf'))), 2)

        # Duplicate upload rejected
        dup_pdf = SimpleUploadedFile('24CS001.pdf', valid_pdf, content_type='application/pdf')
        dup_res = self.client.post(
            '/api/v1/valuation/scripts/upload/',
            {'packet_id': pkt1.id, 'mode': 'INDIVIDUAL', 'files': [dup_pdf]},
        )
        self.assertEqual(dup_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('already been uploaded', dup_res.data['detail'])

        # Individual upload for missing student 24CS003 + packet 2 & ECE packet
        stu3 = StudentMaster.objects.get(register_number='24CS003', packet=pkt1)
        pdf_3 = SimpleUploadedFile('24CS003.pdf', valid_pdf, content_type='application/pdf')
        ind_res = self.client.post(
            '/api/v1/valuation/scripts/upload/',
            {'packet_id': pkt1.id, 'mode': 'INDIVIDUAL', 'student_id': stu3.id, 'files': [pdf_3]},
        )
        self.assertEqual(ind_res.status_code, status.HTTP_201_CREATED, ind_res.data)
        self.assertEqual(ind_res.data['packet_summary']['remaining_to_upload'], 0)

        pdf_4 = SimpleUploadedFile('24CS004.pdf', valid_pdf, content_type='application/pdf')
        self.client.post('/api/v1/valuation/scripts/upload/', {'packet_id': pkt2.id, 'mode': 'BULK', 'files': [pdf_4]})
        pdf_ec = SimpleUploadedFile('24EC001.pdf', valid_pdf, content_type='application/pdf')
        self.client.post('/api/v1/valuation/scripts/upload/', {'packet_id': pkt_ece.id, 'mode': 'BULK', 'files': [pdf_ec]})

        # 7. Examiner Assignment: Department filtering & splitting packet + multi-packet
        elig_cse = self.client.get('/api/v1/valuation/assignments/eligible/', {'staff_id': 'STF001'})
        self.assertEqual(elig_cse.status_code, status.HTTP_200_OK)
        self.assertEqual(elig_cse.data['examiner']['department_code'], 'CSE')
        dept_codes_returned = {s['department_code'] for s in elig_cse.data['scripts']}
        self.assertEqual(dept_codes_returned, {'CSE'})

        # Cross-department assignment must fail
        cross_res = self.client.post(
            '/api/v1/valuation/assignments/assign/',
            {'staff_id': 'STF001', 'packet_id': pkt_ece.id, 'mode': 'PACKET'},
            format='json',
        )
        self.assertEqual(cross_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Department mismatch', cross_res.data['detail'])

        # Option B: Split PKT-CS-01 between STF001 (2 scripts) and STF002 (1 script)
        s1 = AnswerScriptUpload.objects.get(packet=pkt1, student__register_number='24CS001')
        s2 = AnswerScriptUpload.objects.get(packet=pkt1, student__register_number='24CS002')
        s3 = AnswerScriptUpload.objects.get(packet=pkt1, student__register_number='24CS003')

        assign1 = self.client.post(
            '/api/v1/valuation/assignments/assign/',
            {'staff_id': 'STF001', 'packet_id': pkt1.id, 'mode': 'SELECTED', 'script_ids': [s1.id, s2.id]},
            format='json',
        )
        self.assertEqual(assign1.status_code, status.HTTP_201_CREATED, assign1.data)
        self.assertEqual(assign1.data['assigned_count'], 2)

        # Duplicate active assignment prevented
        dup_assign = self.client.post(
            '/api/v1/valuation/assignments/assign/',
            {'staff_id': 'STF002', 'packet_id': pkt1.id, 'mode': 'SELECTED', 'script_ids': [s1.id]},
            format='json',
        )
        self.assertEqual(dup_assign.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('Duplicate active assignment', dup_assign.data['detail'])

        # Option A on PKT-CS-01 assigns remaining unassigned script (s3) to STF002
        assign2 = self.client.post(
            '/api/v1/valuation/assignments/assign/',
            {'staff_id': 'STF002', 'packet_id': pkt1.id, 'mode': 'PACKET'},
            format='json',
        )
        self.assertEqual(assign2.status_code, status.HTTP_201_CREATED, assign2.data)
        self.assertEqual(assign2.data['assigned_count'], 1)
        self.assertEqual(assign2.data['assigned_register_numbers'], ['24CS003'])

        # STF001 also receives PKT-CS-02 (multiple packets for same examiner in same dept)
        assign3 = self.client.post(
            '/api/v1/valuation/assignments/assign/',
            {'staff_id': 'STF001', 'packet_id': pkt2.id, 'mode': 'PACKET'},
            format='json',
        )
        self.assertEqual(assign3.status_code, status.HTTP_201_CREATED, assign3.data)

        # Unassign s2 & verify history preserved
        active_s2 = ExaminerAssignment.objects.get(answer_script=s2, is_active=True)
        un_res = self.client.post(f'/api/v1/valuation/assignments/{active_s2.id}/unassign/', {}, format='json')
        self.assertEqual(un_res.status_code, status.HTTP_200_OK)
        self.assertFalse(un_res.data['is_active'])

        # 8. Examiner login & evaluation workflow (as STF001)
        stf1_token = self._login('STF001', 'pass123')
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {stf1_token}')
        ex_list = self.client.get('/api/v1/valuation/examiner/scripts/')
        self.assertEqual(ex_list.status_code, status.HTTP_200_OK)
        self.assertEqual(ex_list.data['count'], 2)  # s1 + 24CS004

        # Unassigned script s2 should be forbidden for STF001
        forbidden_res = self.client.get(f'/api/v1/valuation/examiner/scripts/{s2.id}/')
        self.assertEqual(forbidden_res.status_code, status.HTTP_403_FORBIDDEN)

        # Evaluate s1 and submit marks (reject decimal marks, accept whole numbers)
        detail_res = self.client.get(f'/api/v1/valuation/examiner/scripts/{s1.id}/')
        self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
        self.assertIs(type(detail_res.data['total_marks']), int)
        self.assertEqual(detail_res.data['total_marks'], 50)
        self.assertIs(type(detail_res.data['summary']['grand_total']), int)
        q1_id = detail_res.data['questions'][0]['id']
        q2_id = detail_res.data['questions'][1]['id']

        bad_eval = self.client.post(
            f'/api/v1/valuation/examiner/scripts/{s1.id}/',
            {
                'marks': [
                    {'template_detail_id': q1_id, 'marks_obtained': '18.50'},
                    {'template_detail_id': q2_id, 'marks_obtained': 25},
                ],
                'submit': False,
            },
            format='json',
        )
        self.assertEqual(bad_eval.status_code, status.HTTP_400_BAD_REQUEST)

        eval_res = self.client.post(
            f'/api/v1/valuation/examiner/scripts/{s1.id}/',
            {
                'marks': [
                    {'template_detail_id': q1_id, 'marks_obtained': 18},
                    {'template_detail_id': q2_id, 'marks_obtained': 25},
                ],
                'submit': True,
                'remarks': 'Verified all answers',
            },
            format='json',
        )
        self.assertEqual(eval_res.status_code, status.HTTP_200_OK, eval_res.data)
        self.assertIs(type(eval_res.data['grand_total']), int)
        self.assertEqual(eval_res.data['grand_total'], 43)
        self.assertEqual(eval_res.data['lot_total'], 18)
        self.assertEqual(eval_res.data['hot_total'], 25)
        self.assertEqual(eval_res.data['evaluation_status'], 'SUBMITTED')
        self.assertTrue(AuditLog.objects.filter(answer_script=s1, action=AuditLog.Action.SUBMITTED).exists())

        ex_list_after = self.client.get('/api/v1/valuation/examiner/scripts/')
        self.assertEqual(ex_list_after.status_code, status.HTTP_200_OK)
        s1_row = next(r for r in ex_list_after.data['results'] if r['answer_script_id'] == s1.id)
        self.assertIs(type(s1_row['grand_total']), int)
        self.assertEqual(s1_row['grand_total'], 43)
        self.assertIs(type(s1_row['total_marks']), int)
        self.assertEqual(s1_row['total_marks'], 50)

        # Save draft with 0 marks on 24CS004 to verify 0 renders as 0 (not '-' or null)
        s4 = AnswerScriptUpload.objects.get(packet=pkt2, student__register_number='24CS004')
        zero_eval = self.client.post(
            f'/api/v1/valuation/examiner/scripts/{s4.id}/',
            {
                'marks': [
                    {'template_detail_id': q1_id, 'marks_obtained': 0},
                    {'template_detail_id': q2_id, 'marks_obtained': 0},
                ],
                'submit': False,
            },
            format='json',
        )
        self.assertEqual(zero_eval.status_code, status.HTTP_200_OK, zero_eval.data)
        self.assertIs(type(zero_eval.data['grand_total']), int)
        self.assertEqual(zero_eval.data['grand_total'], 0)

        # 9. Reports API verification (as Admin)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {admin_token}')
        rep_res = self.client.get('/api/v1/reports/overview/')
        self.assertEqual(rep_res.status_code, status.HTTP_200_OK, rep_res.data)
        summary = rep_res.data['summary']
        self.assertEqual(summary['total_students'], 5)
        self.assertEqual(summary['total_staff'], 3)
        self.assertEqual(summary['total_courses'], 2)
        self.assertEqual(summary['total_packets'], 3)
        self.assertEqual(summary['total_uploaded_scripts'], 5)
        self.assertEqual(summary['pending_script_uploads'], 0)
        self.assertEqual(summary['assigned_scripts'], 3)
        self.assertEqual(summary['unassigned_scripts'], 2)
        self.assertEqual(summary['submitted_evaluation'], 1)

        export_res = self.client.get('/api/v1/reports/export/')
        self.assertEqual(export_res.status_code, status.HTTP_200_OK)
        rep_wb = load_workbook(io.BytesIO(export_res.content))
        self.assertIn('Summary', rep_wb.sheetnames)
        self.assertIn('Packet Status', rep_wb.sheetnames)
        script_ws = rep_wb['Script Allocations']
        exported_marks_by_reg = {
            row[0]: row[8]
            for row in script_ws.iter_rows(min_row=2, values_only=True)
        }
        self.assertEqual(exported_marks_by_reg['24CS001'], 43)
        self.assertEqual(exported_marks_by_reg['24CS004'], 0)
        self.assertEqual(exported_marks_by_reg['24CS002'], '-')

        # Verify integer grand_total in reports overview JSON
        alloc_by_reg = {row['register_number']: row for row in rep_res.data['script_allocations']}
        self.assertIs(type(alloc_by_reg['24CS001']['grand_total']), int)
        self.assertEqual(alloc_by_reg['24CS001']['grand_total'], 43)
        self.assertIs(type(alloc_by_reg['24CS004']['grand_total']), int)
        self.assertEqual(alloc_by_reg['24CS004']['grand_total'], 0)
        self.assertIsNone(alloc_by_reg['24CS002']['grand_total'])

        # Verify template search and status filters
        tpl_filter = self.client.get('/api/v1/valuation/templates/', {'search': '50 Marks', 'is_active': 'true'})
        self.assertEqual(tpl_filter.status_code, status.HTTP_200_OK)
        self.assertEqual(tpl_filter.data['count'], 1)

        pdf_rep_res = self.client.get('/api/v1/reports/export-pdf/')
        self.assertEqual(pdf_rep_res.status_code, status.HTTP_200_OK)
        self.assertTrue(pdf_rep_res.content.startswith(b'%PDF-'))

        # Verify sorting & recent_activity
        sorted_staff = self.client.get('/api/v1/auth/staff/', {'ordering': '-staff_id'})
        self.assertEqual(sorted_staff.status_code, status.HTTP_200_OK)
        self.assertEqual(sorted_staff.data['results'][0]['staff_id'], 'STF003')
        self.assertGreaterEqual(len(rep_res.data['recent_activity']), 1)
