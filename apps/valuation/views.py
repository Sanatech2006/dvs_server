"""Views for valuation workflows: templates, packets, PDF upload, assignment, evaluation, and course materials."""
from pathlib import Path

from django.db.models import Count, Prefetch, ProtectedError, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import CourseMaster, StudentMaster
from apps.accounts.models import StaffMaster
from apps.core.excel import ExcelParseError, build_excel_template, parse_excel_upload
from apps.core.permissions import IsAdminRole, IsExaminerRole
from apps.valuation.models import (
    AnswerScriptUpload,
    CourseQuestionMaterial,
    EvaluationSummary,
    ExaminerAssignment,
    PacketMaster,
    QuestionTemplateMaster,
    StudentMark,
)
from apps.valuation.serializers import (
    AnswerScriptUploadSerializer,
    AuditLogSerializer,
    CourseMaterialOverviewSerializer,
    ExaminerAssignmentHistorySerializer,
    PacketMasterSerializer,
    QuestionTemplateDetailSerializer,
    QuestionTemplateMasterSerializer,
    StudentMarkSerializer,
)
from apps.valuation.services import (
    COURSE_MATERIAL_DOC_LABELS,
    PACKET_HEADER_ALIASES,
    PACKET_TEMPLATE_COLUMNS,
    assign_scripts_to_examiner,
    delete_course_material_document,
    delete_entire_course_material,
    evaluate_script_uploads,
    get_examiner_active_assignments_queryset,
    is_examiner_assigned_to_course,
    persist_valid_script_uploads,
    save_examiner_marks,
    unassign_script_assignment,
    upsert_course_material,
    validate_packet_payload,
)


def _flatten_errors(field_errors: dict[str, list[str]]) -> list[str]:
    messages: list[str] = []
    for msgs in field_errors.values():
        messages.extend(msgs)
    return messages


def _resolve_packet(request_data) -> PacketMaster | None:
    packet_id = request_data.get('packet_id') or request_data.get('packet')
    packet_number = (request_data.get('packet_number') or '').strip()
    if packet_id not in (None, ''):
        return PacketMaster.objects.select_related('course', 'template', 'examination').filter(pk=packet_id).first()
    if packet_number:
        return PacketMaster.objects.select_related('course', 'template', 'examination').filter(
            packet_number__iexact=packet_number
        ).first()
    return None


def _resolve_staff(identifier) -> StaffMaster | None:
    if identifier in (None, ''):
        return None
    text = str(identifier).strip()
    if text.isdigit():
        by_pk = StaffMaster.objects.select_related('user').filter(pk=int(text)).first()
        if by_pk is not None:
            return by_pk
    return StaffMaster.objects.select_related('user').filter(staff_id__iexact=text).first()


def _evaluate_packet_excel(uploaded_file) -> dict:
    parsed_rows = parse_excel_upload(
        uploaded_file,
        required_columns=['packet_number', 'course_code', 'department_code', 'template_name', 'number_of_answer_scripts'],
        header_aliases=PACKET_HEADER_ALIASES,
    )
    seen_packets: dict[str, int] = {}
    rows_result = []
    valid_count = 0
    invalid_count = 0

    for row_number, raw_data in parsed_rows:
        cleaned, errors = validate_packet_payload(
            raw_data,
            seen_packets=seen_packets,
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
                'packet_number': cleaned['packet_number'],
                'course_code': raw_data.get('course_code', ''),
                'department_code': raw_data.get('department_code', ''),
                'template_name': raw_data.get('template_name', ''),
                'number_of_answer_scripts': (
                    cleaned['number_of_answer_scripts']
                    if cleaned['number_of_answer_scripts'] is not None
                    else raw_data.get('number_of_answer_scripts', '')
                ),
                'examination_name': raw_data.get('examination_name', ''),
            },
            'is_valid': is_valid,
            'errors': _flatten_errors(errors),
        })

    return {
        'file_name': getattr(uploaded_file, 'name', 'packets.xlsx'),
        'total_rows': len(rows_result),
        'valid_count': valid_count,
        'invalid_count': invalid_count,
        'rows': rows_result,
    }


class QuestionTemplateListCreateView(generics.ListCreateAPIView):
    """List or create QuestionTemplateMaster records with details."""

    serializer_class = QuestionTemplateMasterSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = (
            QuestionTemplateMaster.objects.prefetch_related('details')
            .annotate(annotated_packets_count=Count('packets'))
        )
        search = (self.request.query_params.get('search') or '').strip()
        is_active = (self.request.query_params.get('is_active') or '').strip().lower()
        if search:
            qs = qs.filter(
                Q(template_name__icontains=search)
                | Q(description__icontains=search)
            )
        if is_active == 'true':
            qs = qs.filter(is_active=True)
        elif is_active == 'false':
            qs = qs.filter(is_active=False)

        allowed_ordering = {
            'template_name', '-template_name',
            'total_marks', '-total_marks',
            'is_active', '-is_active',
            'annotated_packets_count', '-annotated_packets_count',
            'created_at', '-created_at',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering)
        return qs.order_by('template_name')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class QuestionTemplateDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete a QuestionTemplateMaster."""

    serializer_class = QuestionTemplateMasterSerializer
    permission_classes = [IsAdminRole]
    queryset = QuestionTemplateMaster.objects.prefetch_related('details').all()

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            instance.delete()
        except ProtectedError:
            return Response(
                {
                    'detail': (
                        f"Cannot delete template '{instance.template_name}' because packets reference it."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class PacketListCreateView(generics.ListCreateAPIView):
    """List or create PacketMaster records."""

    serializer_class = PacketMasterSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = PacketMaster.objects.select_related('course', 'template', 'examination').annotate(
            annotated_students_count=Count('students', distinct=True),
            annotated_uploaded_count=Count('answer_scripts', distinct=True),
            annotated_assigned_count=Count(
                'examiner_assignments',
                filter=Q(examiner_assignments__is_active=True),
                distinct=True,
            ),
        )
        search = (self.request.query_params.get('search') or '').strip()
        dept = (self.request.query_params.get('department_code') or '').strip()
        course_code = (self.request.query_params.get('course_code') or '').strip()

        if search:
            qs = qs.filter(
                Q(packet_number__icontains=search)
                | Q(course__course_code__icontains=search)
                | Q(course__course_title__icontains=search)
            )
        if dept:
            qs = qs.filter(course__department_code__iexact=dept)
        if course_code:
            qs = qs.filter(course__course_code__iexact=course_code)

        allowed_ordering = {
            'packet_number', '-packet_number',
            'course__course_code', '-course__course_code',
            'course__department_code', '-course__department_code',
            'number_of_answer_scripts', '-number_of_answer_scripts',
            'annotated_uploaded_count', '-annotated_uploaded_count',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering)
        return qs.order_by('packet_number')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class PacketDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete a PacketMaster, including registered & missing students on GET."""

    serializer_class = PacketMasterSerializer
    permission_classes = [IsAdminRole]
    queryset = PacketMaster.objects.select_related('course', 'template', 'examination').all()

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        data = self.get_serializer(instance).data
        uploaded_student_ids = set(
            instance.answer_scripts.values_list('student_id', flat=True)
        )
        students = []
        missing_students = []
        for student in instance.students.all().order_by('register_number'):
            uploaded = student.id in uploaded_student_ids
            entry = {
                'id': student.id,
                'register_number': student.register_number,
                'course_code': student.course_code,
                'has_uploaded_script': uploaded,
            }
            students.append(entry)
            if not uploaded:
                missing_students.append(entry)
        data['students'] = students
        data['missing_students'] = missing_students
        return Response(data)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.answer_scripts.exists():
            return Response(
                {
                    'detail': (
                        f"Cannot delete Packet '{instance.packet_number}' because answer scripts have been uploaded."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        instance.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PacketTemplateDownloadView(APIView):
    """Download Excel template for PacketMaster bulk creation."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        content = build_excel_template('PacketMaster', PACKET_TEMPLATE_COLUMNS)
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="packet_master_template.xlsx"'
        return response


class PacketBulkPreviewView(APIView):
    """Preview and validate PacketMaster Excel import."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_packet_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview, status=status.HTTP_200_OK)


class PacketBulkImportView(APIView):
    """Import valid PacketMaster rows from an uploaded Excel file."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_packet_excel(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if preview['valid_count'] == 0:
            return Response(
                {
                    'detail': 'No valid packet records found to import.',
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
            cleaned, errors = validate_packet_payload(row['data'])
            if errors:
                rejected_records.append({
                    'row_number': row['row_number'],
                    'data': row['data'],
                    'is_valid': False,
                    'errors': _flatten_errors(errors),
                })
                continue
            packet = PacketMaster.objects.create(**cleaned)
            imported_records.append({
                'row_number': row['row_number'],
                'id': packet.id,
                'packet_number': packet.packet_number,
                'course_code': packet.course.course_code,
                'number_of_answer_scripts': packet.number_of_answer_scripts,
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


class AnswerScriptListView(generics.ListAPIView):
    """List uploaded answer scripts with optional packet, department, assignment, and search filters."""

    serializer_class = AnswerScriptUploadSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        active_prefetch = Prefetch(
            'assignments',
            queryset=ExaminerAssignment.objects.select_related('staff').filter(is_active=True),
            to_attr='prefetched_active_assignments',
        )
        qs = AnswerScriptUpload.objects.select_related(
            'packet',
            'packet__course',
            'student',
            'evaluation_summary',
        ).prefetch_related(active_prefetch)

        packet_id = (self.request.query_params.get('packet_id') or '').strip()
        packet_number = (self.request.query_params.get('packet_number') or '').strip()
        dept = (self.request.query_params.get('department_code') or '').strip()
        assigned = (self.request.query_params.get('assigned') or '').strip().lower()
        eval_status = (self.request.query_params.get('status') or '').strip()
        search = (self.request.query_params.get('search') or '').strip()

        if packet_id.isdigit():
            qs = qs.filter(packet_id=int(packet_id))
        if packet_number:
            qs = qs.filter(packet__packet_number__iexact=packet_number)
        if dept:
            qs = qs.filter(packet__course__department_code__iexact=dept)
        if assigned == 'true':
            qs = qs.filter(assignments__is_active=True).distinct()
        elif assigned == 'false':
            qs = qs.exclude(assignments__is_active=True)
        if eval_status:
            qs = qs.filter(evaluation_status__iexact=eval_status)
        if search:
            qs = qs.filter(
                Q(student__register_number__icontains=search)
                | Q(packet__packet_number__icontains=search)
                | Q(packet__course__course_code__icontains=search)
                | Q(original_filename__icontains=search)
            )
        allowed_ordering = {
            'student__register_number', '-student__register_number',
            'packet__packet_number', '-packet__packet_number',
            'evaluation_status', '-evaluation_status',
            'created_at', '-created_at',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering)
        return qs.order_by('packet__packet_number', 'student__register_number')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class AnswerScriptPreviewView(APIView):
    """Validate candidate PDF answer script uploads before persisting anything."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        packet = _resolve_packet(request.data)
        if packet is None:
            return Response(
                {'detail': 'Please select a valid Packet Number.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        files = request.FILES.getlist('files')
        if not files and 'file' in request.FILES:
            files = [request.FILES['file']]
        if not files:
            return Response(
                {'detail': 'Please select at least one PDF answer script file to preview.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        mode = (request.data.get('mode') or 'BULK').strip().upper()
        target_student = None
        student_id = request.data.get('student_id')
        if mode == 'INDIVIDUAL' and student_id not in (None, ''):
            target_student = StudentMaster.objects.filter(pk=student_id, packet=packet).first()
            if target_student is None:
                return Response(
                    {'detail': f"Selected student does not belong to Packet '{packet.packet_number}'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        preview = evaluate_script_uploads(
            packet=packet,
            files=files,
            mode=mode,
            target_student=target_student,
        )
        return Response(preview, status=status.HTTP_200_OK)


class AnswerScriptUploadView(APIView):
    """Persist ONLY valid PDF answer scripts for a selected packet."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        packet = _resolve_packet(request.data)
        if packet is None:
            return Response(
                {'detail': 'Please select a valid Packet Number.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        files = request.FILES.getlist('files')
        if not files and 'file' in request.FILES:
            files = [request.FILES['file']]
        if not files:
            return Response(
                {'detail': 'Please select at least one PDF answer script file to upload.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        mode = (request.data.get('mode') or 'BULK').strip().upper()
        target_student = None
        student_id = request.data.get('student_id')
        if mode == 'INDIVIDUAL' and student_id not in (None, ''):
            target_student = StudentMaster.objects.filter(pk=student_id, packet=packet).first()
            if target_student is None:
                return Response(
                    {'detail': f"Selected student does not belong to Packet '{packet.packet_number}'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        result = persist_valid_script_uploads(
            packet=packet,
            files=files,
            user=request.user,
            mode=mode,
            target_student=target_student,
        )

        if result['uploaded_count'] == 0:
            eval_data = result['evaluation']
            first_error = (
                result['rejected_files'][0]['error_message']
                if result['rejected_files']
                else 'No valid answer script PDFs found to upload.'
            )
            return Response(
                {
                    'detail': first_error,
                    'uploaded_count': 0,
                    'rejected_count': result['rejected_count'],
                    'uploaded_scripts': [],
                    'rejected_files': result['rejected_files'],
                    'packet_warnings': eval_data.get('packet_warnings', []),
                    'missing_scripts': eval_data.get('missing_scripts', []),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result, status=status.HTTP_201_CREATED)


class AnswerScriptDeleteView(APIView):
    """Allow Admin to delete an unassigned & non-submitted answer script."""

    permission_classes = [IsAdminRole]

    def delete(self, request, pk: int):
        script = get_object_or_404(AnswerScriptUpload, pk=pk)
        if script.assignments.filter(is_active=True).exists():
            return Response(
                {'detail': 'Cannot delete an answer script that is actively assigned to an examiner. Unassign it first.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if script.evaluation_status == AnswerScriptUpload.EvaluationStatus.SUBMITTED:
            return Response(
                {'detail': 'Cannot delete an answer script whose evaluation has been submitted.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        pdf_field = script.answer_script_pdf
        script.delete()
        if pdf_field:
            pdf_field.delete(save=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AnswerScriptBulkDeleteView(APIView):
    """Allow Admin to bulk delete unassigned & non-submitted answer scripts."""

    permission_classes = [IsAdminRole]

    def post(self, request):
        ids = request.data.get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Please select at least one answer script.'}, status=status.HTTP_400_BAD_REQUEST)

        scripts = list(AnswerScriptUpload.objects.select_related('student').filter(id__in=ids))
        if not scripts:
            return Response({'detail': 'No matching answer scripts found.'}, status=status.HTTP_404_NOT_FOUND)

        blocked = [
            s.student.register_number
            for s in scripts
            if s.assignments.filter(is_active=True).exists()
            or s.evaluation_status == AnswerScriptUpload.EvaluationStatus.SUBMITTED
        ]
        if blocked:
            return Response(
                {
                    'detail': (
                        f"Cannot delete script(s) {', '.join(blocked)} because they are actively assigned or submitted."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        deleted_count = len(scripts)
        for script in scripts:
            pdf_field = script.answer_script_pdf
            script.delete()
            if pdf_field:
                pdf_field.delete(save=False)

        return Response({'deleted_count': deleted_count}, status=status.HTTP_200_OK)


class AnswerScriptPdfServeView(APIView):
    """Serve an uploaded answer script PDF to Admin or the assigned Examiner."""

    permission_classes = [IsAuthenticated]

    def get(self, request, pk: int):
        script = get_object_or_404(
            AnswerScriptUpload.objects.select_related('packet', 'student'),
            pk=pk,
        )
        user = request.user
        is_admin = getattr(user, 'role', None) == 'ADMIN' or user.is_superuser
        if not is_admin:
            is_assigned_to_user = ExaminerAssignment.objects.filter(
                answer_script=script,
                is_active=True,
            ).filter(Q(examiner=user) | Q(staff__user=user)).exists()
            if not is_assigned_to_user:
                return Response(
                    {'detail': 'You are not assigned to evaluate this answer script.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if not script.answer_script_pdf:
            return Response({'detail': 'PDF file missing on server.'}, status=status.HTTP_404_NOT_FOUND)

        filename = script.original_filename or f'{script.student.register_number}.pdf'
        response = FileResponse(script.answer_script_pdf.open('rb'), content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{filename}"'
        return response


class EligibleScriptsForExaminerView(APIView):
    """
    Given a StaffMaster staff_id (or pk), return examiner details and ONLY
    uploaded answer scripts & packets belonging to that examiner's department_code.
    """

    permission_classes = [IsAdminRole]

    def get(self, request):
        raw_staff = request.query_params.get('staff_id')
        staff = _resolve_staff(raw_staff)
        if staff is None:
            return Response(
                {'detail': 'Please select a valid Staff ID from Staff Master.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        dept = staff.department_code.strip()
        packet_id = (request.query_params.get('packet_id') or '').strip()

        dept_packets = (
            PacketMaster.objects.select_related('course', 'template', 'examination')
            .filter(course__department_code__iexact=dept)
            .annotate(
                annotated_students_count=Count('students', distinct=True),
                annotated_uploaded_count=Count('answer_scripts', distinct=True),
                annotated_assigned_count=Count(
                    'examiner_assignments',
                    filter=Q(examiner_assignments__is_active=True),
                    distinct=True,
                ),
            )
            .filter(annotated_uploaded_count__gt=0)
            .order_by('packet_number')
        )

        active_prefetch = Prefetch(
            'assignments',
            queryset=ExaminerAssignment.objects.select_related('staff').filter(is_active=True),
            to_attr='prefetched_active_assignments',
        )
        scripts_qs = (
            AnswerScriptUpload.objects.select_related('packet', 'packet__course', 'student', 'evaluation_summary')
            .prefetch_related(active_prefetch)
            .filter(packet__course__department_code__iexact=dept)
            .order_by('packet__packet_number', 'student__register_number')
        )
        if packet_id.isdigit():
            scripts_qs = scripts_qs.filter(packet_id=int(packet_id))

        return Response({
            'examiner': {
                'id': staff.id,
                'staff_id': staff.staff_id,
                'staff_name': staff.staff_name,
                'department_code': staff.department_code,
            },
            'packets': PacketMasterSerializer(dept_packets, many=True).data,
            'scripts': AnswerScriptUploadSerializer(scripts_qs, many=True).data,
        })


class AssignScriptsView(APIView):
    """Assign an entire packet or selected uploaded scripts to a StaffMaster examiner."""

    permission_classes = [IsAdminRole]

    def post(self, request):
        staff = _resolve_staff(request.data.get('staff_id'))
        if staff is None:
            return Response(
                {'detail': 'Examiner Staff ID is required and must exist in Staff Master.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        packet = _resolve_packet(request.data)
        if packet is None:
            return Response(
                {'detail': 'Please select a valid Packet.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        mode = (request.data.get('mode') or 'SELECTED').strip().upper()
        script_ids = request.data.get('script_ids') or []
        remarks = str(request.data.get('remarks') or '')

        try:
            result = assign_scripts_to_examiner(
                staff=staff,
                packet=packet,
                mode=mode,
                script_ids=script_ids,
                assigned_by=request.user,
                remarks=remarks,
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_201_CREATED)


class UnassignScriptView(APIView):
    """Unassign an active script assignment while retaining assignment history."""

    permission_classes = [IsAdminRole]

    def post(self, request, pk: int):
        assignment = get_object_or_404(
            ExaminerAssignment.objects.select_related('answer_script__student', 'staff'),
            pk=pk,
        )
        remarks = str(request.data.get('remarks') or '')
        try:
            updated = unassign_script_assignment(
                assignment=assignment,
                performed_by=request.user,
                remarks=remarks,
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(ExaminerAssignmentHistorySerializer(updated).data, status=status.HTTP_200_OK)


class AssignmentHistoryListView(generics.ListAPIView):
    """List script assignments (active and historical) with filters."""

    serializer_class = ExaminerAssignmentHistorySerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = ExaminerAssignment.objects.select_related(
            'answer_script',
            'answer_script__student',
            'packet',
            'packet__course',
            'staff',
            'assigned_by',
            'unassigned_by',
        )
        packet_id = (self.request.query_params.get('packet_id') or '').strip()
        staff_id = (self.request.query_params.get('staff_id') or '').strip()
        is_active = (self.request.query_params.get('is_active') or '').strip().lower()
        dept = (self.request.query_params.get('department_code') or '').strip()

        if packet_id.isdigit():
            qs = qs.filter(packet_id=int(packet_id))
        if staff_id:
            if staff_id.isdigit():
                qs = qs.filter(Q(staff_id=int(staff_id)) | Q(staff__staff_id__iexact=staff_id))
            else:
                qs = qs.filter(staff__staff_id__iexact=staff_id)
        if is_active == 'true':
            qs = qs.filter(is_active=True)
        elif is_active == 'false':
            qs = qs.filter(is_active=False)
        if dept:
            qs = qs.filter(packet__course__department_code__iexact=dept)

        return qs.order_by('-assigned_at', '-id')


class ExaminerAssignedScriptsView(APIView):
    """Return all answer scripts actively assigned to the currently logged-in Examiner."""

    permission_classes = [IsExaminerRole | IsAdminRole]

    def get(self, request):
        user = request.user
        assignments = (
            ExaminerAssignment.objects.filter(is_active=True)
            .filter(Q(examiner=user) | Q(staff__user=user))
            .select_related(
                'answer_script',
                'answer_script__student',
                'answer_script__evaluation_summary',
                'packet',
                'packet__course',
                'packet__template',
                'staff',
            )
            .order_by('packet__packet_number', 'answer_script__student__register_number')
        )

        status_filter = (request.query_params.get('status') or '').strip().upper()
        packet_filter = (request.query_params.get('packet_number') or '').strip()
        if status_filter:
            assignments = assignments.filter(answer_script__evaluation_status=status_filter)
        if packet_filter:
            assignments = assignments.filter(packet__packet_number__iexact=packet_filter)

        items = []
        for a in assignments:
            script = a.answer_script
            try:
                summary = script.evaluation_summary
                grand_total = int(summary.grand_total)
            except EvaluationSummary.DoesNotExist:
                grand_total = None

            items.append({
                'assignment_id': a.id,
                'answer_script_id': script.id,
                'register_number': script.student.register_number,
                'packet_number': a.packet.packet_number,
                'course_code': a.packet.course.course_code,
                'course_title': a.packet.course.course_title,
                'department_code': a.packet.course.department_code,
                'template_name': a.packet.template.template_name,
                'total_marks': int(a.packet.template.total_marks),
                'evaluation_status': script.evaluation_status,
                'grand_total': grand_total,
                'assigned_date': a.assigned_date,
                'submitted_at': script.submitted_at,
            })

        staff_profile = getattr(user, 'staff_master', None)
        return Response({
            'examiner': {
                'username': user.username,
                'staff_id': staff_profile.staff_id if staff_profile else None,
                'staff_name': staff_profile.staff_name if staff_profile else user.get_full_name() or user.username,
                'department_code': staff_profile.department_code if staff_profile else None,
            },
            'count': len(items),
            'results': items,
        })


class ExaminerScriptEvaluationDetailView(APIView):
    """Retrieve evaluation workspace details or save/submit marks for an assigned script."""

    permission_classes = [IsExaminerRole | IsAdminRole]

    def _get_authorized_script(self, request, script_id: int) -> AnswerScriptUpload | None:
        script = get_object_or_404(
            AnswerScriptUpload.objects.select_related(
                'packet',
                'packet__course',
                'packet__template',
                'student',
            ).prefetch_related('packet__template__details', 'marks__template_detail', 'audit_logs__performed_by'),
            pk=script_id,
        )
        user = request.user
        is_admin = getattr(user, 'role', None) == 'ADMIN' or user.is_superuser
        if is_admin:
            return script
        assigned = ExaminerAssignment.objects.filter(
            answer_script=script,
            is_active=True,
        ).filter(Q(examiner=user) | Q(staff__user=user)).exists()
        return script if assigned else None

    def get(self, request, pk: int):
        script = self._get_authorized_script(request, pk)
        if script is None:
            return Response(
                {'detail': 'You are not assigned to evaluate this answer script.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        questions = QuestionTemplateDetailSerializer(
            script.packet.template.details.all().order_by('display_order', 'id'),
            many=True,
        ).data
        existing_marks = StudentMarkSerializer(script.marks.all(), many=True).data

        try:
            summary_obj = script.evaluation_summary
            summary = {
                'lot_total': int(summary_obj.lot_total),
                'mot_total': int(summary_obj.mot_total),
                'hot_total': int(summary_obj.hot_total),
                'grand_total': int(summary_obj.grand_total),
                'submitted_at': summary_obj.submitted_at,
            }
        except EvaluationSummary.DoesNotExist:
            summary = {
                'lot_total': 0,
                'mot_total': 0,
                'hot_total': 0,
                'grand_total': 0,
                'submitted_at': None,
            }

        return Response({
            'answer_script_id': script.id,
            'register_number': script.student.register_number,
            'packet_number': script.packet.packet_number,
            'course_code': script.packet.course.course_code,
            'course_title': script.packet.course.course_title,
            'department_code': script.packet.course.department_code,
            'template_name': script.packet.template.template_name,
            'total_marks': int(script.packet.template.total_marks),
            'evaluation_status': script.evaluation_status,
            'submitted_at': script.submitted_at,
            'questions': questions,
            'marks': existing_marks,
            'summary': summary,
            'audit_logs': AuditLogSerializer(script.audit_logs.all()[:15], many=True).data,
        })

    def post(self, request, pk: int):
        script = self._get_authorized_script(request, pk)
        if script is None:
            return Response(
                {'detail': 'You are not assigned to evaluate this answer script.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        marks_items = request.data.get('marks')
        if not isinstance(marks_items, list):
            return Response(
                {'detail': "'marks' must be a list of {template_detail_id, marks_obtained} entries."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        submit = bool(request.data.get('submit', False))
        remarks = str(request.data.get('remarks') or '')

        try:
            result = save_examiner_marks(
                answer_script=script,
                marks_items=marks_items,
                performed_by=request.user,
                submit=submit,
                remarks=remarks,
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_200_OK)


def _course_material_queryset():
    return CourseMaster.objects.select_related(
        'question_material',
        'question_material__question_paper_uploaded_by',
        'question_material__answer_key_uploaded_by',
    )


def _serialize_course_material_overview(course_id: int) -> dict:
    course_obj = _course_material_queryset().get(pk=course_id)
    return CourseMaterialOverviewSerializer(course_obj).data


class CourseMaterialListCreateView(generics.ListAPIView):
    """List courses with QP/Answer Key status or upload/replace PDFs for a course (Admin only)."""

    serializer_class = CourseMaterialOverviewSerializer
    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        qs = _course_material_queryset()
        search = (self.request.query_params.get('search') or '').strip()
        dept = (self.request.query_params.get('department_code') or '').strip()
        upload_status = (self.request.query_params.get('upload_status') or '').strip().upper()

        if search:
            qs = qs.filter(
                Q(course_code__icontains=search)
                | Q(course_title__icontains=search)
                | Q(department_code__icontains=search)
            )
        if dept:
            qs = qs.filter(department_code__iexact=dept)

        has_qp_q = Q(question_material__question_paper_file__isnull=False) & ~Q(
            question_material__question_paper_file=''
        )
        has_key_q = Q(question_material__answer_key_file__isnull=False) & ~Q(
            question_material__answer_key_file=''
        )

        if upload_status == 'COMPLETE':
            qs = qs.filter(has_qp_q & has_key_q)
        elif upload_status == 'PARTIAL':
            qs = qs.filter((has_qp_q & ~has_key_q) | (~has_qp_q & has_key_q))
        elif upload_status == 'UPLOADED':
            qs = qs.filter(has_qp_q | has_key_q)
        elif upload_status == 'NOT_UPLOADED':
            qs = qs.filter(Q(question_material__isnull=True) | (~has_qp_q & ~has_key_q))

        allowed_ordering = {
            'course_code', '-course_code',
            'course_title', '-course_title',
            'department_code', '-department_code',
            'question_material__updated_at', '-question_material__updated_at',
        }
        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering in allowed_ordering:
            return qs.order_by(ordering, 'course_code')
        return qs.order_by('course_code', 'department_code', 'year', 'semester')

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)

    def post(self, request):
        course_id = request.data.get('course') or request.data.get('course_id')
        if not course_id:
            return Response(
                {'detail': 'Please select a valid Course Code.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        course = CourseMaster.objects.filter(pk=course_id).first()
        if course is None:
            return Response(
                {'detail': 'Selected course does not exist.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        qp_file = request.FILES.get('question_paper')
        key_file = request.FILES.get('answer_key')
        try:
            _, created = upsert_course_material(
                course=course,
                question_paper_file=qp_file,
                answer_key_file=key_file,
                user=request.user,
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        payload = _serialize_course_material_overview(course.id)
        return Response(
            payload,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class CourseMaterialDetailView(APIView):
    """Retrieve, replace, or delete a CourseQuestionMaterial record (Admin only)."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, pk: int):
        material = get_object_or_404(CourseQuestionMaterial, pk=pk)
        return Response(_serialize_course_material_overview(material.course_id))

    def patch(self, request, pk: int):
        material = get_object_or_404(
            CourseQuestionMaterial.objects.select_related('course'),
            pk=pk,
        )
        qp_file = request.FILES.get('question_paper')
        key_file = request.FILES.get('answer_key')
        try:
            upsert_course_material(
                course=material.course,
                question_paper_file=qp_file,
                answer_key_file=key_file,
                user=request.user,
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(_serialize_course_material_overview(material.course_id), status=status.HTTP_200_OK)

    def delete(self, request, pk: int):
        material = get_object_or_404(CourseQuestionMaterial, pk=pk)
        delete_entire_course_material(material=material)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CourseMaterialDocumentView(APIView):
    """Serve (Admin or assigned Examiner) or delete (Admin only) a single QP / Answer Key PDF."""

    def get_permissions(self):
        if self.request.method == 'DELETE':
            return [IsAdminRole()]
        return [IsAuthenticated()]

    def _validate_doc_type(self, doc_type: str) -> bool:
        return doc_type in COURSE_MATERIAL_DOC_LABELS

    def get(self, request, pk: int, doc_type: str):
        if not self._validate_doc_type(doc_type):
            return Response({'detail': 'Invalid document type.'}, status=status.HTTP_404_NOT_FOUND)

        material = get_object_or_404(
            CourseQuestionMaterial.objects.select_related('course'),
            pk=pk,
        )
        user = request.user
        is_admin = getattr(user, 'role', None) == 'ADMIN' or user.is_superuser
        if not is_admin:
            is_examiner = getattr(user, 'role', None) == 'EXAMINER'
            if not is_examiner or not is_examiner_assigned_to_course(user, material.course_id):
                return Response(
                    {'detail': 'You are not assigned to access materials for this course.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if doc_type == CourseQuestionMaterial.DocumentType.QUESTION_PAPER:
            file_field = material.question_paper_file
            original_name = material.question_paper_original_filename
            label = 'Question Paper'
        else:
            file_field = material.answer_key_file
            original_name = material.answer_key_original_filename
            label = 'Answer Key'

        if not file_field or not file_field.name:
            return Response(
                {'detail': f'{label} has not been uploaded for this course.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not file_field.storage.exists(file_field.name):
            return Response(
                {'detail': f'{label} file is missing on server.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        raw_name = original_name or f'{material.course.course_code}_{doc_type}.pdf'
        safe_name = Path(raw_name).name.replace('"', '').replace('\r', '').replace('\n', '').strip()
        if not safe_name:
            safe_name = f'{material.course.course_code}_{doc_type}.pdf'

        download_flag = (request.query_params.get('download') or '').strip().lower() in ('1', 'true', 'yes')
        disposition = 'attachment' if download_flag else 'inline'

        response = FileResponse(file_field.open('rb'), content_type='application/pdf')
        response['Content-Disposition'] = f'{disposition}; filename="{safe_name}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, no-store'
        return response

    def delete(self, request, pk: int, doc_type: str):
        if not self._validate_doc_type(doc_type):
            return Response({'detail': 'Invalid document type.'}, status=status.HTTP_404_NOT_FOUND)

        material = get_object_or_404(CourseQuestionMaterial, pk=pk)
        try:
            result = delete_course_material_document(material=material, doc_type=doc_type)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                **result,
                'course_material': _serialize_course_material_overview(result['course_id']),
            },
            status=status.HTTP_200_OK,
        )


class ExaminerCourseMaterialsView(APIView):
    """Return Question Papers and Answer Keys for courses actively assigned to the logged-in Examiner."""

    permission_classes = [IsExaminerRole | IsAdminRole]

    def get(self, request):
        user = request.user
        active_assignments = (
            get_examiner_active_assignments_queryset(user)
            .select_related('packet', 'packet__course')
        )

        course_stats: dict[int, dict] = {}
        for assignment in active_assignments:
            cid = assignment.packet.course_id
            entry = course_stats.setdefault(cid, {'scripts_count': 0, 'packets': set()})
            entry['scripts_count'] += 1
            entry['packets'].add(assignment.packet.packet_number)

        courses_qs = _course_material_queryset().filter(id__in=course_stats.keys())
        search = (request.query_params.get('search') or '').strip()
        if search:
            courses_qs = courses_qs.filter(
                Q(course_code__icontains=search)
                | Q(course_title__icontains=search)
                | Q(department_code__icontains=search)
            )

        availability = (request.query_params.get('availability') or '').strip().upper()
        has_qp_q = Q(question_material__question_paper_file__isnull=False) & ~Q(
            question_material__question_paper_file=''
        )
        has_key_q = Q(question_material__answer_key_file__isnull=False) & ~Q(
            question_material__answer_key_file=''
        )
        if availability in ('READY', 'COMPLETE'):
            courses_qs = courses_qs.filter(has_qp_q & has_key_q)
        elif availability == 'PARTIAL':
            courses_qs = courses_qs.filter((has_qp_q & ~has_key_q) | (~has_qp_q & has_key_q))
        elif availability == 'NOT_UPLOADED':
            courses_qs = courses_qs.filter(Q(question_material__isnull=True) | (~has_qp_q & ~has_key_q))
        elif availability == 'MISSING':
            courses_qs = courses_qs.filter(Q(question_material__isnull=True) | ~has_qp_q | ~has_key_q)
        elif availability == 'AVAILABLE':
            courses_qs = courses_qs.filter(has_qp_q | has_key_q)

        courses = list(courses_qs.order_by('course_code', 'department_code', 'year', 'semester'))
        for course_obj in courses:
            stats = course_stats.get(course_obj.id, {'scripts_count': 0, 'packets': set()})
            course_obj.assigned_scripts_count = stats['scripts_count']
            course_obj.assigned_packet_numbers = sorted(stats['packets'])

        serialized = CourseMaterialOverviewSerializer(courses, many=True).data
        staff_profile = getattr(user, 'staff_master', None)
        return Response({
            'examiner': {
                'username': user.username,
                'staff_id': staff_profile.staff_id if staff_profile else None,
                'staff_name': staff_profile.staff_name if staff_profile else user.get_full_name() or user.username,
                'department_code': staff_profile.department_code if staff_profile else None,
            },
            'count': len(serialized),
            'results': serialized,
        })
