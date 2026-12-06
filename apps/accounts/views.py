"""Views for JWT authentication, user profile, and StaffMaster CRUD & Excel bulk import."""
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import HttpResponse
from rest_framework import generics, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from apps.core.excel import ExcelParseError, build_excel_template, parse_excel_upload
from apps.core.permissions import IsAdminRole

from .models import StaffMaster
from .serializers import (
    CustomTokenObtainPairSerializer,
    StaffMasterSerializer,
    serialize_user_profile,
)
from .services import (
    STAFF_HEADER_ALIASES,
    STAFF_TEMPLATE_COLUMNS,
    save_staff_record,
    validate_staff_payload,
)


def _flatten_errors(field_errors: dict[str, list[str]]) -> list[str]:
    messages: list[str] = []
    for msgs in field_errors.values():
        messages.extend(msgs)
    return messages


def _evaluate_staff_excel_rows(uploaded_file) -> dict:
    parsed_rows = parse_excel_upload(
        uploaded_file,
        required_columns=['staff_id', 'staff_name', 'department_code', 'password'],
        header_aliases=STAFF_HEADER_ALIASES,
    )
    seen_staff_ids: dict[str, int] = {}
    rows_result = []
    valid_count = 0
    invalid_count = 0

    for row_number, raw_data in parsed_rows:
        cleaned, errors = validate_staff_payload(
            raw_data,
            seen_staff_ids=seen_staff_ids,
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
                'staff_id': cleaned['staff_id'],
                'staff_name': cleaned['staff_name'],
                'department_code': cleaned['department_code'],
                'password': '••••••' if cleaned['password'] else '',
                '_raw_password': cleaned['password'],
            },
            'is_valid': is_valid,
            'errors': _flatten_errors(errors),
        })

    return {
        'file_name': getattr(uploaded_file, 'name', 'staff.xlsx'),
        'total_rows': len(rows_result),
        'valid_count': valid_count,
        'invalid_count': invalid_count,
        'rows': rows_result,
    }


class CustomTokenObtainPairView(TokenObtainPairView):
    """Obtain JWT tokens with user role and profile details."""

    serializer_class = CustomTokenObtainPairSerializer


class CurrentUserView(APIView):
    """Return authenticated user profile and linked staff details."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(serialize_user_profile(request.user))


class StaffListCreateView(generics.ListCreateAPIView):
    """List or create StaffMaster records (Admin only)."""

    serializer_class = StaffMasterSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        qs = StaffMaster.objects.select_related('user').annotate(
            active_assignments_count=Count(
                'script_assignments',
                filter=Q(script_assignments__is_active=True),
            )
        )
        search = (self.request.query_params.get('search') or '').strip()
        dept = (self.request.query_params.get('department_code') or '').strip()
        if search:
            qs = qs.filter(
                Q(staff_id__icontains=search)
                | Q(staff_name__icontains=search)
                | Q(department_code__icontains=search)
            )
        if dept:
            qs = qs.filter(department_code__iexact=dept)

        allowed_ordering = {
            'staff_id', '-staff_id',
            'staff_name', '-staff_name',
            'department_code', '-department_code',
            'created_at', '-created_at',
            'active_assignments_count', '-active_assignments_count',
        }
        ordering = (self.request.query_params.get('ordering') or 'staff_id').strip()
        if ordering not in allowed_ordering:
            ordering = 'staff_id'
        return qs.order_by(ordering)

    def list(self, request, *args, **kwargs):
        if request.query_params.get('all') == 'true':
            serializer = self.get_serializer(self.get_queryset(), many=True)
            return Response({'results': serializer.data, 'count': len(serializer.data)})
        return super().list(request, *args, **kwargs)


class StaffDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete a StaffMaster record (Admin only)."""

    serializer_class = StaffMasterSerializer
    permission_classes = [IsAdminRole]
    queryset = StaffMaster.objects.select_related('user').all()

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        linked_user = instance.user
        try:
            with transaction.atomic():
                instance.delete()
                if linked_user and linked_user.username not in ('admin', 'examiner') and not linked_user.is_superuser:
                    linked_user.delete()
        except ProtectedError:
            return Response(
                {
                    'detail': (
                        f"Cannot delete staff '{instance.staff_id} - {instance.staff_name}' "
                        f"because answer scripts are assigned to this examiner."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class StaffDepartmentListView(APIView):
    """Return distinct department codes from StaffMaster."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        departments = list(
            StaffMaster.objects.values_list('department_code', flat=True)
            .distinct()
            .order_by('department_code')
        )
        return Response({'departments': departments})


class StaffTemplateDownloadView(APIView):
    """Download Excel template for Staff Management."""

    permission_classes = [IsAdminRole]

    def get(self, request):
        content = build_excel_template('StaffMaster', STAFF_TEMPLATE_COLUMNS)
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="staff_master_template.xlsx"'
        return response


class StaffBulkPreviewView(APIView):
    """Parse and validate an uploaded Staff Excel file without importing."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_staff_excel_rows(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        for row in preview['rows']:
            row['data'].pop('_raw_password', None)
        return Response(preview, status=status.HTTP_200_OK)


class StaffBulkImportView(APIView):
    """Validate and import valid StaffMaster rows from an uploaded Excel file."""

    permission_classes = [IsAdminRole]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        try:
            preview = _evaluate_staff_excel_rows(uploaded_file)
        except ExcelParseError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if preview['valid_count'] == 0:
            for row in preview['rows']:
                row['data'].pop('_raw_password', None)
            return Response(
                {
                    'detail': 'No valid staff records were found to import. Please fix the validation errors and try again.',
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
            raw_pw = row['data'].pop('_raw_password', '')
            if not row['is_valid']:
                rejected_records.append(row)
                continue

            payload = {
                'staff_id': row['data']['staff_id'],
                'staff_name': row['data']['staff_name'],
                'department_code': row['data']['department_code'],
                'password': raw_pw,
            }
            cleaned, errors = validate_staff_payload(payload)
            if errors:
                rejected_records.append({
                    'row_number': row['row_number'],
                    'data': row['data'],
                    'is_valid': False,
                    'errors': _flatten_errors(errors),
                })
                continue

            staff = save_staff_record(cleaned)
            imported_records.append({
                'row_number': row['row_number'],
                'id': staff.id,
                'staff_id': staff.staff_id,
                'staff_name': staff.staff_name,
                'department_code': staff.department_code,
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


class StaffBulkDeleteView(APIView):
    """Delete multiple StaffMaster records atomically if unreferenced."""

    permission_classes = [IsAdminRole]

    def post(self, request):
        ids = request.data.get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Please select at least one staff record.'}, status=status.HTTP_400_BAD_REQUEST)

        staff_qs = list(StaffMaster.objects.select_related('user').filter(id__in=ids))
        if not staff_qs:
            return Response({'detail': 'No matching staff records found.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            with transaction.atomic():
                users_to_delete = []
                for staff in staff_qs:
                    linked = staff.user
                    staff.delete()
                    if linked and linked.username not in ('admin', 'examiner') and not linked.is_superuser:
                        users_to_delete.append(linked)
                for u in users_to_delete:
                    u.delete()
        except ProtectedError:
            return Response(
                {'detail': 'One or more selected staff members have answer script assignments and cannot be deleted.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({'deleted_count': len(staff_qs)}, status=status.HTTP_200_OK)
