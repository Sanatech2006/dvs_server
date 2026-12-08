"""Views for CourseMaster, Examination, and StudentMaster (CRUD + Excel Templates & Bulk Import)."""
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import HttpResponse
from rest_framework import generics, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.excel import ExcelParseError, build_excel_template, parse_excel_upload
from apps.core.permissions import IsAdminRole

from .models import CourseMaster, Examination, StudentMaster
from .serializers import CourseMasterSerializer, ExaminationSerializer, StudentMasterSerializer
from .services import (
    COURSE_HEADER_ALIASES,
    COURSE_TEMPLATE_COLUMNS,
    STUDENT_HEADER_ALIASES,
    STUDENT_TEMPLATE_COLUMNS,
    save_course_record,
    save_student_record,
    validate_course_payload,
    validate_student_payload,
)


def _flatten_errors(field_errors: dict[str, list[str]]) -> list[str]:
    messages: list[str] = []
    for msgs in field_errors.values():
        messages.extend(msgs)
    return messages


def _evaluate_course_excel(uploaded_file) -> dict:
    parsed_rows = parse_excel_upload(
        uploaded_file,
        required_columns=['course_code', 'course_title', 'department_code'],
        header_aliases=COURSE_HEADER_ALIASES,
    )
    seen_keys: dict[tuple[str, str, int | None, int | None], int] = {}
    rows_result = []
    valid_count = 0
    invalid_count = 0

    for row_number, raw_data in parsed_rows:
        cleaned, errors = validate_course_payload(
            raw_data,
            seen_keys=seen_keys,
            row_number=row_number,
        )
        is_valid = len(errors) == 0
        if is_valid:
            valid_count += 1
        else:
            invalid_count += 1

        raw_year = raw_data.get('year')
        raw_semester = raw_data.get('semester')
        rows_result.append({
            'row_number': row_number,
            'data': {
                'course_code': cleaned['course_code'],
                'course_title': cleaned['course_title'],
                'department_code': cleaned['department_code'],
                'year': cleaned['year'] if cleaned['year'] is not None else (raw_year if raw_year not in (None, '') else None),
                'semester': (
                    cleaned['semester']
                    if cleaned['semester'] is not None
                    else (raw_semester if raw_semester not in (None, '') else None)
                ),
            },
            'is_valid': is_valid,
            'errors': _flatten_errors(errors),
        })

    return {
        'file_name': getattr(uploaded_file, 'name', 'courses.xlsx'),
        'total_rows': len(rows_result),
        'valid_count': valid_count,
        'invalid_count': invalid_count,
        'rows': rows_result,
    }


def _evaluate_student_excel(uploaded_file) -> dict:
    parsed_rows = parse_excel_upload(
        uploaded_file,
        required_columns=['register_number', 'course_code', 'packet_number'],
        header_aliases=STUDENT_HEADER_ALIASES,
    )
    seen_pairs: dict[tuple[str, str], int] = {}
    batch_packet_counts: dict[str, int] = {}
    rows_result = []
    valid_count = 0
    invalid_count = 0

    for row_number, raw_data in parsed_rows:
        cleaned, errors = validate_student_payload(
            raw_data,
            seen_pairs=seen_pairs,
            batch_packet_counts=batch_packet_counts,
            row_number=row_number,
        )
        is_valid = len(errors) == 0
        if is_valid:
            valid_count += 1
        else:
            invalid_count += 1

        rows_result.append({
            'row_number': row_number,
            'data': {
                'register_number': cleaned['register_number'],
                'course_code': cleaned['course_code'],
                'packet_number': cleaned['packet_number'],
            },
            'is_valid': is_valid,
            'errors': _flatten_errors(errors),
        })

    return {
        'file_name': getattr(uploaded_file, 'name', 'students.xlsx'),
        'total_rows': len(rows_result),
        'valid_count': valid_count,
        'invalid_count': invalid_count,
        'rows': rows_result,
    }


class CourseListCreateView(generics.ListCreateAPIView):
    """List or create CourseMaster records (Admin only)."""

    serializer_class = CourseMasterSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = CourseMaster.objects.annotate(annotated_packets_count=Count('packets'))
        search = (self.request.query_params.get('search') or '').strip()
        dept = (self.request.query_params.get('department_code') or '').strip()
        year = (self.request.query_params.get('year') or '').strip()
        semester = (self.request.query_params.get('semester') or '').strip()

        if search:
            qs = qs.filter(
                Q(course_code__icontains=search)
                | Q(course_title__icontains=search)
                | Q(department_code__icontains=search)
            )
        if dept:
            qs = qs.filter(department_code__iexact=dept)
        if year.isdigit():
            qs = qs.filter(year=int(year))
        if semester.isdigit():
            qs = qs.filter(semester=int(semester))

        allowed_ordering = {
            'course_code', '-course_code',
            'course_title', '-course_title',
            'department_code', '-department_code',
            'year', '-year',
            'semester', '-semester',
            'annotated_packets_count', '-annotated_packets_count',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering)
        return qs.order_by('course_code', 'department_code', 'year', 'semester')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class CourseDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete a CourseMaster record (Admin only)."""

    serializer_class = CourseMasterSerializer
    permission_classes = [IsAdminRole]
    queryset = CourseMaster.objects.all()

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            instance.delete()
        except ProtectedError:
            has_packets = instance.packets.exists()
            has_materials = hasattr(instance, 'question_material')
            if has_packets and has_materials:
                reason = 'packets and question paper / answer key files are linked to it'
            elif has_materials:
                reason = 'question paper or answer key files are linked to it'
            else:
                reason = 'packets are linked to it'
            return Response(
                {
                    'detail': (
                        f"Cannot delete course '{instance.course_code} - {instance.course_title}' "
                        f"because {reason}."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class CourseTemplateDownloadView(APIView):
    """Download Excel template for Course Management."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        content = build_excel_template('CourseMaster', COURSE_TEMPLATE_COLUMNS)
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="course_master_template.xlsx"'
        return response


class CourseBulkPreviewView(APIView):
    """Preview and validate CourseMaster Excel import without persisting."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_course_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview, status=status.HTTP_200_OK)


class CourseBulkImportView(APIView):
    """Import valid CourseMaster rows from an uploaded Excel file."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_course_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if preview['valid_count'] == 0:
            return Response(
                {
                    'detail': 'No valid course records were found to import. Please review the row errors.',
                    'total_rows': preview['total_rows'],
                    'imported_count': 0,
                    'rejected_count': preview['invalid_count'],
                    'imported_records': [],
                    'rejected_records': [r for r in preview['rows'] if not r['is_valid']],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        imported_records = []
        rejected_records = []

        for row in preview['rows']:
            if not row['is_valid']:
                rejected_records.append(row)
                continue
            cleaned, errors = validate_course_payload(row['data'])
            if errors:
                rejected_records.append({
                    'row_number': row['row_number'],
                    'data': row['data'],
                    'is_valid': False,
                    'errors': _flatten_errors(errors),
                })
                continue
            course = save_course_record(cleaned)
            imported_records.append({
                'row_number': row['row_number'],
                'id': course.id,
                'course_code': course.course_code,
                'course_title': course.course_title,
                'department_code': course.department_code,
                'year': course.year,
                'semester': course.semester,
            })

        return Response(
            {
                'file_name': preview['file_name'],
                'total_rows': preview['total_rows'],
                'imported_count': len(imported_records),
                'rejected_count': len(rejected_records),
                'imported_records': imported_records,
                'rejected_records': rejected_records,
            },
            status=status.HTTP_201_CREATED if imported_records else status.HTTP_400_BAD_REQUEST,
        )


class ExaminationListCreateView(generics.ListCreateAPIView):
    """List or create Examination sessions."""

    serializer_class = ExaminationSerializer
    permission_classes = [IsAdminRole]
    queryset = Examination.objects.all().order_by('-start_date', 'examination_name')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class ExaminationDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete an Examination session."""

    serializer_class = ExaminationSerializer
    permission_classes = [IsAdminRole]
    queryset = Examination.objects.all()


class StudentListCreateView(generics.ListCreateAPIView):
    """List or create StudentMaster records (Admin only)."""

    serializer_class = StudentMasterSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = StudentMaster.objects.select_related('packet', 'packet__course').annotate(
            uploaded_scripts_count=Count('answer_scripts')
        )
        search = (self.request.query_params.get('search') or '').strip()
        course_code = (self.request.query_params.get('course_code') or '').strip()
        packet_number = (self.request.query_params.get('packet_number') or '').strip()
        department_code = (self.request.query_params.get('department_code') or '').strip()

        if search:
            qs = qs.filter(
                Q(register_number__icontains=search)
                | Q(course_code__icontains=search)
                | Q(packet__packet_number__icontains=search)
            )
        if course_code:
            qs = qs.filter(course_code__iexact=course_code)
        if packet_number:
            qs = qs.filter(packet__packet_number__iexact=packet_number)
        if department_code:
            qs = qs.filter(packet__course__department_code__iexact=department_code)

        allowed_ordering = {
            'register_number', '-register_number',
            'course_code', '-course_code',
            'packet__packet_number', '-packet__packet_number',
            'packet__course__department_code', '-packet__course__department_code',
            'created_at', '-created_at',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering)
        return qs.order_by('packet__packet_number', 'register_number')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class StudentDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete a StudentMaster record (Admin only)."""

    serializer_class = StudentMasterSerializer
    permission_classes = [IsAdminRole]
    queryset = StudentMaster.objects.select_related('packet', 'packet__course').all()


class StudentTemplateDownloadView(APIView):
    """Download Excel template for Student Management."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        content = build_excel_template('StudentMaster', STUDENT_TEMPLATE_COLUMNS)
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="student_master_template.xlsx"'
        return response


class StudentBulkPreviewView(APIView):
    """Preview and validate StudentMaster Excel import without persisting."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_student_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview, status=status.HTTP_200_OK)


class StudentBulkImportView(APIView):
    """Import valid StudentMaster rows from an uploaded Excel file."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_student_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if preview['valid_count'] == 0:
            return Response(
                {
                    'detail': 'No valid student records were found to import. Please fix the validation errors.',
                    'total_rows': preview['total_rows'],
                    'imported_count': 0,
                    'rejected_count': preview['invalid_count'],
                    'imported_records': [],
                    'rejected_records': [r for r in preview['rows'] if not r['is_valid']],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        imported_records = []
        rejected_records = []

        for row in preview['rows']:
            if not row['is_valid']:
                rejected_records.append(row)
                continue
            cleaned, errors = validate_student_payload(row['data'])
            if errors:
                rejected_records.append({
                    'row_number': row['row_number'],
                    'data': row['data'],
                    'is_valid': False,
                    'errors': _flatten_errors(errors),
                })
                continue
            student = save_student_record(cleaned)
            imported_records.append({
                'row_number': row['row_number'],
                'id': student.id,
                'register_number': student.register_number,
                'course_code': student.course_code,
                'packet_number': student.packet_id,
            })

        return Response(
            {
                'file_name': preview['file_name'],
                'total_rows': preview['total_rows'],
                'imported_count': len(imported_records),
                'rejected_count': len(rejected_records),
                'imported_records': imported_records,
                'rejected_records': rejected_records,
            },
            status=status.HTTP_201_CREATED if imported_records else status.HTTP_400_BAD_REQUEST,
        )


class CourseBulkDeleteView(APIView):
    """Delete multiple unreferenced CourseMaster records atomically."""

    permission_classes = [IsAdminRole]

    def post(self, request):
        ids = request.data.get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Please select at least one course.'}, status=status.HTTP_400_BAD_REQUEST)

        qs = CourseMaster.objects.filter(id__in=ids)
        count = qs.count()
        if count == 0:
            return Response({'detail': 'No matching courses found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            with transaction.atomic():
                qs.delete()
        except ProtectedError:
            return Response(
                {
                    'detail': (
                        'One or more selected courses have linked packets or question paper / '
                        'answer key files and cannot be deleted.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({'deleted_count': count}, status=status.HTTP_200_OK)


class StudentBulkDeleteView(APIView):
    """Delete multiple StudentMaster records atomically (unless scripts are actively assigned/submitted)."""

    permission_classes = [IsAdminRole]

    def post(self, request):
        ids = request.data.get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Please select at least one student.'}, status=status.HTTP_400_BAD_REQUEST)

        students = list(StudentMaster.objects.filter(id__in=ids))
        if not students:
            return Response({'detail': 'No matching students found.'}, status=status.HTTP_404_NOT_FOUND)

        blocked = [
            s.register_number
            for s in students
            if s.answer_scripts.filter(assignments__is_active=True).exists()
            or s.answer_scripts.filter(evaluation_status='SUBMITTED').exists()
        ]
        if blocked:
            return Response(
                {
                    'detail': (
                        f"Cannot delete student(s) {', '.join(blocked)} because their answer scripts "
                        f'are actively assigned or submitted.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            StudentMaster.objects.filter(id__in=[s.id for s in students]).delete()
        return Response({'deleted_count': len(students)}, status=status.HTTP_200_OK)
