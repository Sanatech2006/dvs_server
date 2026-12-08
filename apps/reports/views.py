"""Real-time database reporting, Excel export, and PDF export views for DVS."""
import io
from datetime import date

from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import CourseMaster, StudentMaster
from apps.accounts.models import StaffMaster
from apps.core.permissions import IsAdminRole
from apps.valuation.models import (
    AnswerScriptUpload,
    AuditLog,
    EvaluationSummary,
    ExaminerAssignment,
    PacketMaster,
)


def _parse_iso_date(raw: str | None) -> date | None:
    text = (raw or '').strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _build_reports_payload(params) -> dict:
    dept = (params.get('department_code') or '').strip()
    course_code = (params.get('course_code') or '').strip()
    packet_number = (params.get('packet_number') or '').strip()
    staff_id = (params.get('staff_id') or '').strip()
    assignment_status = (params.get('assignment_status') or '').strip().lower()
    start_date = _parse_iso_date(params.get('start_date'))
    end_date = _parse_iso_date(params.get('end_date'))

    students_qs = StudentMaster.objects.all()
    staff_qs = StaffMaster.objects.all()
    courses_qs = CourseMaster.objects.all()
    packets_qs = PacketMaster.objects.select_related('course', 'template', 'examination')
    scripts_qs = AnswerScriptUpload.objects.select_related(
        'packet',
        'packet__course',
        'student',
        'evaluation_summary',
    )
    active_assignments_qs = ExaminerAssignment.objects.filter(is_active=True)

    if dept:
        students_qs = students_qs.filter(packet__course__department_code__iexact=dept)
        staff_qs = staff_qs.filter(department_code__iexact=dept)
        courses_qs = courses_qs.filter(department_code__iexact=dept)
        packets_qs = packets_qs.filter(course__department_code__iexact=dept)
        scripts_qs = scripts_qs.filter(packet__course__department_code__iexact=dept)
        active_assignments_qs = active_assignments_qs.filter(packet__course__department_code__iexact=dept)

    if course_code:
        students_qs = students_qs.filter(course_code__iexact=course_code)
        courses_qs = courses_qs.filter(course_code__iexact=course_code)
        packets_qs = packets_qs.filter(course__course_code__iexact=course_code)
        scripts_qs = scripts_qs.filter(packet__course__course_code__iexact=course_code)
        active_assignments_qs = active_assignments_qs.filter(packet__course__course_code__iexact=course_code)

    if packet_number:
        students_qs = students_qs.filter(packet__packet_number__iexact=packet_number)
        packets_qs = packets_qs.filter(packet_number__iexact=packet_number)
        scripts_qs = scripts_qs.filter(packet__packet_number__iexact=packet_number)
        active_assignments_qs = active_assignments_qs.filter(packet__packet_number__iexact=packet_number)

    if staff_id:
        staff_qs = staff_qs.filter(staff_id__iexact=staff_id)
        active_assignments_qs = active_assignments_qs.filter(staff__staff_id__iexact=staff_id)
        scripts_qs = scripts_qs.filter(
            assignments__is_active=True,
            assignments__staff__staff_id__iexact=staff_id,
        ).distinct()

    script_date_filter = Q()
    assign_date_filter = Q()
    if start_date:
        scripts_qs = scripts_qs.filter(created_at__date__gte=start_date)
        active_assignments_qs = active_assignments_qs.filter(assigned_date__gte=start_date)
        script_date_filter &= Q(answer_scripts__created_at__date__gte=start_date)
        assign_date_filter &= Q(examiner_assignments__assigned_date__gte=start_date)
    if end_date:
        scripts_qs = scripts_qs.filter(created_at__date__lte=end_date)
        active_assignments_qs = active_assignments_qs.filter(assigned_date__lte=end_date)
        script_date_filter &= Q(answer_scripts__created_at__date__lte=end_date)
        assign_date_filter &= Q(examiner_assignments__assigned_date__lte=end_date)

    # Packet-wise breakdown
    annotated_packets = packets_qs.annotate(
        registered_students=Count('students', distinct=True),
        uploaded_scripts=Count('answer_scripts', filter=script_date_filter, distinct=True),
        assigned_scripts=Count(
            'examiner_assignments',
            filter=Q(examiner_assignments__is_active=True) & assign_date_filter,
            distinct=True,
        ),
        submitted_scripts=Count(
            'answer_scripts',
            filter=Q(answer_scripts__evaluation_status=AnswerScriptUpload.EvaluationStatus.SUBMITTED)
            & script_date_filter,
            distinct=True,
        ),
    ).order_by('packet_number')

    packet_status_list = []
    total_expected_scripts = 0
    total_pending_uploads = 0
    for pkt in annotated_packets:
        expected = pkt.number_of_answer_scripts
        uploaded = pkt.uploaded_scripts
        pending_uploads = max(0, expected - uploaded)
        unassigned = max(0, uploaded - pkt.assigned_scripts)
        total_expected_scripts += expected
        total_pending_uploads += pending_uploads

        if uploaded == 0:
            upload_state = 'Not Started'
        elif uploaded >= expected:
            upload_state = 'Complete'
        else:
            upload_state = 'Partial'

        packet_status_list.append({
            'id': pkt.id,
            'packet_number': pkt.packet_number,
            'course_code': pkt.course.course_code,
            'course_title': pkt.course.course_title,
            'department_code': pkt.course.department_code,
            'expected_scripts': expected,
            'registered_students': pkt.registered_students,
            'uploaded_scripts': uploaded,
            'pending_uploads': pending_uploads,
            'assigned_scripts': pkt.assigned_scripts,
            'unassigned_scripts': unassigned,
            'submitted_scripts': pkt.submitted_scripts,
            'upload_status': upload_state,
        })

    total_uploaded = scripts_qs.count()
    assigned_count = active_assignments_qs.count()
    unassigned_count = max(0, total_uploaded - assigned_count)

    summary = {
        'total_students': students_qs.count(),
        'total_staff': staff_qs.count(),
        'total_courses': courses_qs.count(),
        'total_packets': packets_qs.count(),
        'total_expected_scripts': total_expected_scripts,
        'total_uploaded_scripts': total_uploaded,
        'pending_script_uploads': total_pending_uploads,
        'assigned_scripts': assigned_count,
        'unassigned_scripts': unassigned_count,
        'pending_evaluation': scripts_qs.filter(
            evaluation_status=AnswerScriptUpload.EvaluationStatus.PENDING
        ).count(),
        'in_progress_evaluation': scripts_qs.filter(
            evaluation_status=AnswerScriptUpload.EvaluationStatus.IN_PROGRESS
        ).count(),
        'submitted_evaluation': scripts_qs.filter(
            evaluation_status=AnswerScriptUpload.EvaluationStatus.SUBMITTED
        ).count(),
    }

    # Examiner-wise script allocation
    staff_assign_q = Q(script_assignments__is_active=True)
    if start_date:
        staff_assign_q &= Q(script_assignments__assigned_date__gte=start_date)
    if end_date:
        staff_assign_q &= Q(script_assignments__assigned_date__lte=end_date)

    staff_annotated = staff_qs.annotate(
        total_assigned=Count(
            'script_assignments',
            filter=staff_assign_q,
            distinct=True,
        ),
        pending_count=Count(
            'script_assignments',
            filter=staff_assign_q
            & Q(script_assignments__answer_script__evaluation_status=AnswerScriptUpload.EvaluationStatus.PENDING),
            distinct=True,
        ),
        in_progress_count=Count(
            'script_assignments',
            filter=staff_assign_q
            & Q(script_assignments__answer_script__evaluation_status=AnswerScriptUpload.EvaluationStatus.IN_PROGRESS),
            distinct=True,
        ),
        submitted_count=Count(
            'script_assignments',
            filter=staff_assign_q
            & Q(script_assignments__answer_script__evaluation_status=AnswerScriptUpload.EvaluationStatus.SUBMITTED),
            distinct=True,
        ),
        packets_count=Count(
            'script_assignments__packet',
            filter=staff_assign_q,
            distinct=True,
        ),
    ).prefetch_related(
        Prefetch(
            'script_assignments',
            queryset=ExaminerAssignment.objects.select_related('packet').filter(is_active=True),
            to_attr='active_assignments_list',
        )
    ).order_by('staff_id')

    examiner_allocation = []
    for member in staff_annotated:
        packet_nums = sorted({a.packet.packet_number for a in getattr(member, 'active_assignments_list', [])})
        examiner_allocation.append({
            'id': member.id,
            'staff_id': member.staff_id,
            'staff_name': member.staff_name,
            'department_code': member.department_code,
            'total_assigned': member.total_assigned,
            'pending_count': member.pending_count,
            'in_progress_count': member.in_progress_count,
            'submitted_count': member.submitted_count,
            'packets_count': member.packets_count,
            'packet_numbers': packet_nums,
        })

    # Course-wise script details
    courses_annotated = courses_qs.annotate(
        packets_count=Count('packets', distinct=True),
        registered_students=Count('packets__students', distinct=True),
        uploaded_scripts=Count('packets__answer_scripts', distinct=True),
        assigned_scripts=Count(
            'packets__examiner_assignments',
            filter=Q(packets__examiner_assignments__is_active=True),
            distinct=True,
        ),
        submitted_scripts=Count(
            'packets__answer_scripts',
            filter=Q(packets__answer_scripts__evaluation_status=AnswerScriptUpload.EvaluationStatus.SUBMITTED),
            distinct=True,
        ),
    ).order_by('course_code', 'department_code', 'year', 'semester')

    expected_by_course_id = dict(
        packets_qs.values('course_id')
        .annotate(total_expected=Coalesce(Sum('number_of_answer_scripts'), 0))
        .values_list('course_id', 'total_expected')
    )
    course_details = []
    for c in courses_annotated:
        expected = expected_by_course_id.get(c.id, 0)
        uploaded = c.uploaded_scripts
        assigned = c.assigned_scripts
        course_details.append({
            'id': c.id,
            'course_code': c.course_code,
            'course_title': c.course_title,
            'department_code': c.department_code,
            'year': c.year,
            'semester': c.semester,
            'packets_count': c.packets_count,
            'registered_students': c.registered_students,
            'expected_scripts': expected,
            'uploaded_scripts': uploaded,
            'pending_uploads': max(0, expected - uploaded),
            'assigned_scripts': assigned,
            'unassigned_scripts': max(0, uploaded - assigned),
            'submitted_scripts': c.submitted_scripts,
        })

    # Detailed script allocation rows
    active_assignment_exists = ExaminerAssignment.objects.filter(
        answer_script=OuterRef('pk'),
        is_active=True,
    )
    detailed_scripts_qs = scripts_qs.annotate(has_active=Exists(active_assignment_exists)).prefetch_related(
        Prefetch(
            'assignments',
            queryset=ExaminerAssignment.objects.select_related('staff').filter(is_active=True),
            to_attr='active_assignments_list',
        )
    )
    if assignment_status == 'assigned':
        detailed_scripts_qs = detailed_scripts_qs.filter(has_active=True)
    elif assignment_status == 'unassigned':
        detailed_scripts_qs = detailed_scripts_qs.filter(has_active=False)

    script_allocations = []
    for script in detailed_scripts_qs.order_by('packet__packet_number', 'student__register_number'):
        active_list = getattr(script, 'active_assignments_list', [])
        active = active_list[0] if active_list else None
        try:
            grand_total = int(script.evaluation_summary.grand_total)
        except EvaluationSummary.DoesNotExist:
            grand_total = None

        script_allocations.append({
            'id': script.id,
            'register_number': script.student.register_number,
            'packet_number': script.packet.packet_number,
            'course_code': script.packet.course.course_code,
            'course_title': script.packet.course.course_title,
            'department_code': script.packet.course.department_code,
            'filename': script.original_filename or f'{script.student.register_number}.pdf',
            'uploaded_at': script.created_at,
            'is_assigned': active is not None,
            'assigned_staff_id': active.staff.staff_id if active else None,
            'assigned_staff_name': active.staff.staff_name if active else None,
            'assigned_date': active.assigned_date if active else None,
            'evaluation_status': script.evaluation_status,
            'grand_total': grand_total,
        })

    # Real recent AuditLog activity
    recent_logs = AuditLog.objects.select_related(
        'answer_script__student',
        'answer_script__packet',
        'performed_by',
    ).order_by('-timestamp', '-id')[:10]
    recent_activity = [
        {
            'id': log.id,
            'action': log.action,
            'register_number': log.answer_script.student.register_number,
            'packet_number': log.answer_script.packet.packet_number,
            'performed_by': log.performed_by.username if log.performed_by else 'system',
            'remarks': log.remarks,
            'timestamp': log.timestamp,
        }
        for log in recent_logs
    ]

    all_depts = sorted(
        set(CourseMaster.objects.values_list('department_code', flat=True))
        | set(StaffMaster.objects.values_list('department_code', flat=True))
    )
    all_courses = list(
        CourseMaster.objects.values('course_code', 'course_title', 'department_code')
        .distinct()
        .order_by('course_code')
    )
    all_packets = list(
        PacketMaster.objects.values('id', 'packet_number', 'course__course_code', 'course__department_code')
        .order_by('packet_number')
    )
    all_staff = list(
        StaffMaster.objects.values('id', 'staff_id', 'staff_name', 'department_code')
        .order_by('staff_id')
    )

    return {
        'summary': summary,
        'examiner_allocation': examiner_allocation,
        'packet_status': packet_status_list,
        'course_details': course_details,
        'script_allocations': script_allocations,
        'recent_activity': recent_activity,
        'filter_options': {
            'departments': all_depts,
            'courses': all_courses,
            'packets': all_packets,
            'staff': all_staff,
        },
    }


class ReportsOverviewView(APIView):
    """Return live aggregated reports directly from PostgreSQL database tables."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        return Response(_build_reports_payload(request.query_params))


class ReportsExportExcelView(APIView):
    """Export live reports workbook (.xlsx) from database queries."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        payload = _build_reports_payload(request.query_params)
        wb = Workbook()
        header_fill = PatternFill(start_color='136F58', end_color='136F58', fill_type='solid')
        header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')

        def write_sheet(ws, title, headers, rows):
            ws.title = title[:31]
            for c_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=1, column=c_idx, value=h)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal='left', vertical='center')
                ws.column_dimensions[get_column_letter(c_idx)].width = max(len(h) + 6, 18)
            ws.freeze_panes = 'A2'
            for r_idx, row_vals in enumerate(rows, start=2):
                for c_idx, val in enumerate(row_vals, start=1):
                    ws.cell(row=r_idx, column=c_idx, value=val)

        ws_sum = wb.active
        summary = payload['summary']
        write_sheet(
            ws_sum,
            'Summary',
            ['Metric', 'Count'],
            [
                ['Total Students', summary['total_students']],
                ['Total Staff', summary['total_staff']],
                ['Total Courses', summary['total_courses']],
                ['Total Packets', summary['total_packets']],
                ['Total Expected Answer Scripts', summary['total_expected_scripts']],
                ['Total Answer Scripts Uploaded', summary['total_uploaded_scripts']],
                ['Pending Answer Script Uploads', summary['pending_script_uploads']],
                ['Assigned Answer Scripts', summary['assigned_scripts']],
                ['Unassigned Answer Scripts', summary['unassigned_scripts']],
                ['Pending Evaluation', summary['pending_evaluation']],
                ['In Progress Evaluation', summary['in_progress_evaluation']],
                ['Submitted Evaluation', summary['submitted_evaluation']],
            ],
        )

        write_sheet(
            wb.create_sheet(),
            'Packet Status',
            [
                'Packet Number', 'Course Code', 'Course Title', 'Department',
                'Expected Scripts', 'Registered Students', 'Uploaded', 'Pending Uploads',
                'Assigned', 'Unassigned', 'Submitted', 'Upload Status',
            ],
            [
                [
                    p['packet_number'], p['course_code'], p['course_title'], p['department_code'],
                    p['expected_scripts'], p['registered_students'], p['uploaded_scripts'],
                    p['pending_uploads'], p['assigned_scripts'], p['unassigned_scripts'],
                    p['submitted_scripts'], p['upload_status'],
                ]
                for p in payload['packet_status']
            ],
        )

        write_sheet(
            wb.create_sheet(),
            'Examiner Allocation',
            [
                'Staff ID', 'Staff Name', 'Department', 'Total Assigned',
                'Pending', 'In Progress', 'Submitted', 'Packets Covered',
            ],
            [
                [
                    e['staff_id'], e['staff_name'], e['department_code'], e['total_assigned'],
                    e['pending_count'], e['in_progress_count'], e['submitted_count'],
                    ', '.join(e['packet_numbers']) or '-',
                ]
                for e in payload['examiner_allocation']
            ],
        )

        write_sheet(
            wb.create_sheet(),
            'Course Details',
            [
                'Course Code', 'Course Title', 'Department', 'Year', 'Semester',
                'Packets', 'Students', 'Expected Scripts', 'Uploaded',
                'Pending Uploads', 'Assigned', 'Unassigned', 'Submitted',
            ],
            [
                [
                    c['course_code'],
                    c['course_title'],
                    c['department_code'],
                    c['year'] if c['year'] is not None else '-',
                    c['semester'] if c['semester'] is not None else '-',
                    c['packets_count'], c['registered_students'], c['expected_scripts'],
                    c['uploaded_scripts'], c['pending_uploads'], c['assigned_scripts'],
                    c['unassigned_scripts'], c['submitted_scripts'],
                ]
                for c in payload['course_details']
            ],
        )

        write_sheet(
            wb.create_sheet(),
            'Script Allocations',
            [
                'Register Number', 'Packet Number', 'Course Code', 'Department',
                'Filename', 'Assignment Status', 'Assigned Examiner', 'Evaluation Status', 'Grand Total',
            ],
            [
                [
                    s['register_number'], s['packet_number'], s['course_code'], s['department_code'],
                    s['filename'], 'Assigned' if s['is_assigned'] else 'Unassigned',
                    f"{s['assigned_staff_id']} - {s['assigned_staff_name']}" if s['is_assigned'] else '-',
                    s['evaluation_status'],
                    s['grand_total'] if s['grand_total'] is not None else '-',
                ]
                for s in payload['script_allocations']
            ],
        )

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        response = HttpResponse(
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="dvs_reports.xlsx"'
        return response


class ReportsExportPdfView(APIView):
    """Export live reports summary and tables as a styled PDF document."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        payload = _build_reports_payload(request.query_params)
        buf = io.BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=landscape(A4),
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=14 * mm,
            bottomMargin=14 * mm,
        )
        styles = getSampleStyleSheet()
        elements = []

        brand_green = colors.HexColor('#136F58')
        slate_bg = colors.HexColor('#F4F7F6')
        border_col = colors.HexColor('#D1DBD7')

        elements.append(Paragraph('<b>Digital Valuation System — Valuation & Allocation Report</b>', styles['Title']))
        elements.append(
            Paragraph(
                f"Generated on {timezone.localtime().strftime('%Y-%m-%d %H:%M')}",
                styles['Normal'],
            )
        )
        elements.append(Spacer(1, 6 * mm))

        def build_table(title_text, data_rows, empty_msg):
            elements.append(Paragraph(f'<b>{title_text}</b>', styles['Heading2']))
            elements.append(Spacer(1, 2 * mm))
            if len(data_rows) <= 1:
                elements.append(Paragraph(empty_msg, styles['Normal']))
                elements.append(Spacer(1, 5 * mm))
                return
            tbl = Table(data_rows, repeatRows=1)
            tbl.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), brand_green),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, slate_bg]),
                ('GRID', (0, 0), (-1, -1), 0.5, border_col),
                ('LEFTPADDING', (0, 0), (-1, -1), 6),
                ('RIGHTPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 5),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ]))
            elements.append(tbl)
            elements.append(Spacer(1, 6 * mm))

        s = payload['summary']
        summary_rows = [
            ['Metric', 'Count', 'Metric', 'Count'],
            ['Total Students', s['total_students'], 'Uploaded Answer Scripts', s['total_uploaded_scripts']],
            ['Total Staff', s['total_staff'], 'Pending Script Uploads', s['pending_script_uploads']],
            ['Total Courses', s['total_courses'], 'Assigned Scripts', s['assigned_scripts']],
            ['Total Packets', s['total_packets'], 'Unassigned Scripts', s['unassigned_scripts']],
            ['Pending Evaluation', s['pending_evaluation'], 'Submitted Evaluation', s['submitted_evaluation']],
        ]
        build_table('1. Executive Summary', summary_rows, 'No summary metrics.')

        pkt_rows = [
            ['Packet', 'Course', 'Dept', 'Students', 'Uploaded/Exp', 'Pending', 'Assigned', 'Unassigned', 'Status']
        ] + [
            [
                p['packet_number'], p['course_code'], p['department_code'], p['registered_students'],
                f"{p['uploaded_scripts']}/{p['expected_scripts']}", p['pending_uploads'],
                p['assigned_scripts'], p['unassigned_scripts'], p['upload_status'],
            ]
            for p in payload['packet_status']
        ]
        build_table('2. Packet-wise Upload & Assignment Status', pkt_rows, 'No packet records available.')

        ex_rows = [['Staff ID', 'Examiner Name', 'Dept', 'Assigned', 'Pending', 'In Progress', 'Submitted', 'Packets']] + [
            [
                e['staff_id'], e['staff_name'], e['department_code'], e['total_assigned'],
                e['pending_count'], e['in_progress_count'], e['submitted_count'],
                ', '.join(e['packet_numbers']) or '-',
            ]
            for e in payload['examiner_allocation']
        ]
        build_table('3. Examiner-wise Script Allocation', ex_rows, 'No examiner records available.')

        doc.build(elements)
        buf.seek(0)
        response = HttpResponse(buf.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = 'attachment; filename="dvs_reports.pdf"'
        return response
