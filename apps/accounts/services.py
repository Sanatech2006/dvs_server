"""Shared validation and persistence services for StaffMaster (manual and Excel)."""
from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.db import transaction

from apps.accounts.models import StaffMaster

User = get_user_model()

STAFF_TEMPLATE_COLUMNS = [
    {
        'name': 'staff_id',
        'required': True,
        'description': 'Unique staff identifier (up to 50 characters). Also used as examiner login username.',
        'example': 'STF101',
        'width': 20,
    },
    {
        'name': 'staff_name',
        'required': True,
        'description': 'Full name of the staff member / examiner (up to 255 characters).',
        'example': 'Dr. A. Kumar',
        'width': 30,
    },
    {
        'name': 'department_code',
        'required': True,
        'description': 'Department code matching course department_code (up to 50 characters).',
        'example': 'CSE',
        'width': 22,
    },
    {
        'name': 'password',
        'required': True,
        'description': 'Initial password for the staff account (stored securely hashed).',
        'example': 'Welcome@123',
        'width': 22,
    },
]

STAFF_HEADER_ALIASES = {
    'staffid': 'staff_id',
    'staff_code': 'staff_id',
    'id': 'staff_id',
    'staffname': 'staff_name',
    'name': 'staff_name',
    'department': 'department_code',
    'departmentcode': 'department_code',
    'dept_code': 'department_code',
    'dept': 'department_code',
}


def validate_staff_payload(
    raw_data: dict[str, Any],
    *,
    instance: StaffMaster | None = None,
    seen_staff_ids: dict[str, int] | None = None,
    row_number: int | None = None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """
    Validate StaffMaster input consistently across manual creation and Excel bulk import.

    Returns (cleaned_data, field_errors).
    """
    errors: dict[str, list[str]] = {}

    staff_id = str(raw_data.get('staff_id') or '').strip()
    staff_name = str(raw_data.get('staff_name') or '').strip()
    department_code = str(raw_data.get('department_code') or '').strip().upper()
    password = str(raw_data.get('password') or '').strip()

    if not staff_id:
        errors.setdefault('staff_id', []).append('Staff ID is required.')
    elif len(staff_id) > 50:
        errors.setdefault('staff_id', []).append('Staff ID must be at most 50 characters.')
    else:
        existing_qs = StaffMaster.objects.filter(staff_id__iexact=staff_id)
        if instance is not None:
            existing_qs = existing_qs.exclude(pk=instance.pk)
        if existing_qs.exists():
            errors.setdefault('staff_id', []).append(
                f"Duplicate record: Staff ID '{staff_id}' already exists."
            )
        else:
            user_qs = User.objects.filter(username__iexact=staff_id)
            if instance is not None and instance.user_id:
                user_qs = user_qs.exclude(pk=instance.user_id)
            conflicting_user = user_qs.first()
            if conflicting_user is not None:
                has_other_staff = (
                    hasattr(conflicting_user, 'staff_master')
                    and conflicting_user.staff_master is not None
                    and (instance is None or conflicting_user.staff_master.pk != instance.pk)
                )
                if conflicting_user.role == User.Role.ADMIN or conflicting_user.is_superuser or has_other_staff:
                    errors.setdefault('staff_id', []).append(
                        f"Staff ID '{staff_id}' conflicts with an existing system user account."
                    )

        if seen_staff_ids is not None:
            key = staff_id.lower()
            if key in seen_staff_ids:
                errors.setdefault('staff_id', []).append(
                    f"Duplicate Staff ID '{staff_id}' in file (first appeared on row {seen_staff_ids[key]})."
                )
            elif row_number is not None and not errors.get('staff_id'):
                seen_staff_ids[key] = row_number

    if not staff_name:
        errors.setdefault('staff_name', []).append('Staff Name is required.')
    elif len(staff_name) > 255:
        errors.setdefault('staff_name', []).append('Staff Name must be at most 255 characters.')

    if not department_code:
        errors.setdefault('department_code', []).append('Department Code is required.')
    elif len(department_code) > 50:
        errors.setdefault('department_code', []).append('Department Code must be at most 50 characters.')

    is_create = instance is None
    if is_create and not password:
        errors.setdefault('password', []).append('Password is required.')
    elif password and len(password) > 128:
        errors.setdefault('password', []).append('Password must be at most 128 characters.')

    cleaned = {
        'staff_id': staff_id,
        'staff_name': staff_name,
        'department_code': department_code,
        'password': password,
    }
    return cleaned, errors


@transaction.atomic
def save_staff_record(cleaned_data: dict[str, str], instance: StaffMaster | None = None) -> StaffMaster:
    """Create or update a StaffMaster record and sync its linked Examiner User account."""
    staff_id = cleaned_data['staff_id']
    staff_name = cleaned_data['staff_name']
    department_code = cleaned_data['department_code']
    raw_password = cleaned_data.get('password', '')

    if instance is None:
        linked_user = User.objects.filter(username__iexact=staff_id).first()
        hashed_pw = make_password(raw_password)
        if linked_user is None:
            linked_user = User.objects.create(
                username=staff_id,
                password=hashed_pw,
                first_name=staff_name[:150],
                role=User.Role.EXAMINER,
                is_active=True,
            )
        else:
            linked_user.role = User.Role.EXAMINER
            linked_user.first_name = staff_name[:150]
            linked_user.password = hashed_pw
            linked_user.save(update_fields=['role', 'first_name', 'password'])

        return StaffMaster.objects.create(
            user=linked_user,
            staff_id=staff_id,
            staff_name=staff_name,
            department_code=department_code,
            password=hashed_pw,
        )

    instance.staff_id = staff_id
    instance.staff_name = staff_name
    instance.department_code = department_code
    update_fields = ['staff_id', 'staff_name', 'department_code', 'updated_at']
    if raw_password:
        hashed_pw = make_password(raw_password)
        instance.password = hashed_pw
        update_fields.append('password')

    if instance.user_id:
        user = instance.user
        user.username = staff_id
        user.first_name = staff_name[:150]
        user_fields = ['username', 'first_name']
        if raw_password:
            user.password = instance.password
            user_fields.append('password')
        user.save(update_fields=user_fields)

    instance.save(update_fields=update_fields)
    return instance
