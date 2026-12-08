"""Shared validation and persistence services for CourseMaster and StudentMaster."""
from __future__ import annotations

from typing import Any

from django.db import transaction

from apps.academics.models import CourseMaster, StudentMaster
from apps.valuation.models import PacketMaster

COURSE_TEMPLATE_COLUMNS = [
    {
        'name': 'course_code',
        'required': True,
        'description': 'Course code (up to 50 characters, e.g. CS301).',
        'example': 'CS301',
        'width': 20,
    },
    {
        'name': 'course_title',
        'required': True,
        'description': 'Official course title (up to 255 characters).',
        'example': 'Database Management Systems',
        'width': 36,
    },
    {
        'name': 'department_code',
        'required': True,
        'description': 'Department offering this course (up to 50 characters).',
        'example': 'CSE',
        'width': 22,
    },
    {
        'name': 'year',
        'required': False,
        'description': 'Optional academic year as a whole integer between 1 and 6.',
        'example': '2',
        'width': 14,
        'text_format': False,
    },
    {
        'name': 'semester',
        'required': False,
        'description': 'Optional semester number as a whole integer between 1 and 12.',
        'example': '4',
        'width': 14,
        'text_format': False,
    },
]

COURSE_HEADER_ALIASES = {
    'coursecode': 'course_code',
    'code': 'course_code',
    'coursetitle': 'course_title',
    'title': 'course_title',
    'course_name': 'course_title',
    'department': 'department_code',
    'departmentcode': 'department_code',
    'dept_code': 'department_code',
    'dept': 'department_code',
    'sem': 'semester',
}

STUDENT_TEMPLATE_COLUMNS = [
    {
        'name': 'register_number',
        'required': True,
        'description': 'Student Register Number (up to 50 chars). PDF filenames must match <register_number>.pdf.',
        'example': '24CS001',
        'width': 24,
    },
    {
        'name': 'course_code',
        'required': True,
        'description': 'Existing Course Code from Course Master (must match the packet course).',
        'example': 'CS301',
        'width': 20,
    },
    {
        'name': 'packet_number',
        'required': True,
        'description': 'Existing Packet Number from Packet Master.',
        'example': 'PKT-CS301-01',
        'width': 24,
    },
]

STUDENT_HEADER_ALIASES = {
    'registernumber': 'register_number',
    'reg_no': 'register_number',
    'regno': 'register_number',
    'register_no': 'register_number',
    'coursecode': 'course_code',
    'course': 'course_code',
    'packetnumber': 'packet_number',
    'packet': 'packet_number',
    'packet_no': 'packet_number',
}


def _parse_positive_int(
    raw: Any,
    field_label: str,
    min_val: int,
    max_val: int,
    *,
    required: bool = True,
) -> tuple[int | None, str | None]:
    if raw is None:
        text = ''
    elif isinstance(raw, bool):
        return None, f"{field_label} must be a valid integer (received '{raw}')."
    else:
        text = str(raw).strip()

    if text == '':
        if required:
            return None, f'{field_label} is required.'
        return None, None
    try:
        # Reject non-integer floats like "1.5"
        if '.' in text:
            num_float = float(text)
            if not num_float.is_integer():
                return None, f'{field_label} must be a whole integer.'
            val = int(num_float)
        else:
            val = int(text)
    except (ValueError, TypeError):
        return None, f"{field_label} must be a valid integer (received '{text}')."

    if val < min_val or val > max_val:
        return None, f'{field_label} must be between {min_val} and {max_val}.'
    return val, None


def _format_course_scope(department_code: str, year_val: int | None, sem_val: int | None) -> str:
    parts = [department_code]
    if year_val is not None:
        parts.append(f'Year {year_val}')
    if sem_val is not None:
        parts.append(f'Sem {sem_val}')
    return ', '.join(parts)


def validate_course_payload(
    raw_data: dict[str, Any],
    *,
    instance: CourseMaster | None = None,
    seen_keys: dict[tuple[str, str, int | None, int | None], int] | None = None,
    row_number: int | None = None,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Validate CourseMaster payload consistently across manual creation and Excel bulk import."""
    errors: dict[str, list[str]] = {}

    course_code = str(raw_data.get('course_code') or '').strip().upper()
    course_title = str(raw_data.get('course_title') or '').strip()
    department_code = str(raw_data.get('department_code') or '').strip().upper()

    if not course_code:
        errors.setdefault('course_code', []).append('Course Code is required.')
    elif len(course_code) > 50:
        errors.setdefault('course_code', []).append('Course Code must be at most 50 characters.')

    if not course_title:
        errors.setdefault('course_title', []).append('Course Title is required.')
    elif len(course_title) > 255:
        errors.setdefault('course_title', []).append('Course Title must be at most 255 characters.')

    if not department_code:
        errors.setdefault('department_code', []).append('Department Code is required.')
    elif len(department_code) > 50:
        errors.setdefault('department_code', []).append('Department Code must be at most 50 characters.')

    year_val, year_err = _parse_positive_int(raw_data.get('year'), 'Year', 1, 6, required=False)
    if year_err:
        errors.setdefault('year', []).append(year_err)

    sem_val, sem_err = _parse_positive_int(raw_data.get('semester'), 'Semester', 1, 12, required=False)
    if sem_err:
        errors.setdefault('semester', []).append(sem_err)

    if course_code and department_code and not errors.get('year') and not errors.get('semester'):
        dup_qs = CourseMaster.objects.filter(
            course_code__iexact=course_code,
            department_code__iexact=department_code,
            year=year_val,
            semester=sem_val,
        )
        if instance is not None:
            dup_qs = dup_qs.exclude(pk=instance.pk)
        scope_label = _format_course_scope(department_code, year_val, sem_val)
        if dup_qs.exists():
            errors.setdefault('course_code', []).append(
                f"Duplicate course: '{course_code}' ({scope_label}) already exists."
            )

        if seen_keys is not None:
            batch_key = (course_code.lower(), department_code.lower(), year_val, sem_val)
            if batch_key in seen_keys:
                errors.setdefault('course_code', []).append(
                    f"Duplicate course in file: '{course_code}' ({scope_label}) "
                    f"already appears on row {seen_keys[batch_key]}."
                )
            elif row_number is not None and not errors:
                seen_keys[batch_key] = row_number

    cleaned = {
        'course_code': course_code,
        'course_title': course_title,
        'department_code': department_code,
        'year': year_val,
        'semester': sem_val,
    }
    return cleaned, errors


@transaction.atomic
def save_course_record(cleaned_data: dict[str, Any], instance: CourseMaster | None = None) -> CourseMaster:
    """Create or update a CourseMaster record."""
    if instance is None:
        return CourseMaster.objects.create(**cleaned_data)

    old_code = instance.course_code
    for field, val in cleaned_data.items():
        setattr(instance, field, val)
    instance.save()

    if old_code != instance.course_code:
        StudentMaster.objects.filter(packet__course=instance).update(course_code=instance.course_code)
    return instance


def validate_student_payload(
    raw_data: dict[str, Any],
    *,
    instance: StudentMaster | None = None,
    seen_pairs: dict[tuple[str, str], int] | None = None,
    batch_packet_counts: dict[str, int] | None = None,
    row_number: int | None = None,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Validate StudentMaster payload including foreign keys, uniqueness, and packet capacity."""
    errors: dict[str, list[str]] = {}

    register_number = str(raw_data.get('register_number') or '').strip()
    course_code = str(raw_data.get('course_code') or '').strip().upper()
    raw_packet = raw_data.get('packet_number') if 'packet_number' in raw_data else raw_data.get('packet')
    packet_number = str(raw_packet or '').strip()

    if not register_number:
        errors.setdefault('register_number', []).append('Register Number is required.')
    elif len(register_number) > 50:
        errors.setdefault('register_number', []).append('Register Number must be at most 50 characters.')

    if not course_code:
        errors.setdefault('course_code', []).append('Course Code is required.')
    elif len(course_code) > 50:
        errors.setdefault('course_code', []).append('Course Code must be at most 50 characters.')
    elif not CourseMaster.objects.filter(course_code__iexact=course_code).exists():
        errors.setdefault('course_code', []).append(
            f"Foreign key error: Course Code '{course_code}' was not found in Course Master."
        )

    packet_obj: PacketMaster | None = None
    if not packet_number:
        errors.setdefault('packet_number', []).append('Packet Number is required.')
    elif len(packet_number) > 50:
        errors.setdefault('packet_number', []).append('Packet Number must be at most 50 characters.')
    else:
        packet_obj = PacketMaster.objects.select_related('course').filter(packet_number__iexact=packet_number).first()
        if packet_obj is None:
            errors.setdefault('packet_number', []).append(
                f"Foreign key error: Packet Number '{packet_number}' was not found in Packet Master."
            )

    if packet_obj is not None and course_code and not errors.get('course_code'):
        pkt_course_code = packet_obj.course.course_code.strip().upper()
        if pkt_course_code != course_code:
            errors.setdefault('course_code', []).append(
                f"Course mismatch: Packet '{packet_obj.packet_number}' belongs to Course '{packet_obj.course.course_code}', "
                f"not '{course_code}'."
            )

    if register_number and packet_obj is not None:
        dup_qs = StudentMaster.objects.filter(
            register_number__iexact=register_number,
            packet=packet_obj,
        )
        if instance is not None:
            dup_qs = dup_qs.exclude(pk=instance.pk)
        if dup_qs.exists():
            errors.setdefault('register_number', []).append(
                f"Duplicate record: Register Number '{register_number}' is already registered in Packet '{packet_obj.packet_number}'."
            )

        if seen_pairs is not None:
            pair_key = (register_number.lower(), packet_obj.packet_number.lower())
            if pair_key in seen_pairs:
                errors.setdefault('register_number', []).append(
                    f"Duplicate record in file: Register Number '{register_number}' with Packet '{packet_obj.packet_number}' "
                    f"already appears on row {seen_pairs[pair_key]}."
                )

        # Check packet capacity limit
        existing_students_qs = StudentMaster.objects.filter(packet=packet_obj)
        if instance is not None:
            existing_students_qs = existing_students_qs.exclude(pk=instance.pk)
        existing_count = existing_students_qs.count()
        pending_count = (batch_packet_counts or {}).get(packet_obj.packet_number, 0)

        if existing_count + pending_count >= packet_obj.number_of_answer_scripts:
            errors.setdefault('packet_number', []).append(
                f"Packet capacity exceeded: Packet '{packet_obj.packet_number}' has a limit of "
                f"{packet_obj.number_of_answer_scripts} script(s) and already has "
                f"{existing_count + pending_count} registered student(s)."
            )

        if not errors:
            if seen_pairs is not None and row_number is not None:
                seen_pairs[(register_number.lower(), packet_obj.packet_number.lower())] = row_number
            if batch_packet_counts is not None:
                batch_packet_counts[packet_obj.packet_number] = pending_count + 1

    cleaned = {
        'register_number': register_number,
        'course_code': packet_obj.course.course_code if packet_obj is not None and not errors.get('course_code') else course_code,
        'packet': packet_obj,
        'packet_number': packet_obj.packet_number if packet_obj is not None else packet_number,
    }
    return cleaned, errors


@transaction.atomic
def save_student_record(cleaned_data: dict[str, Any], instance: StudentMaster | None = None) -> StudentMaster:
    """Create or update a StudentMaster record."""
    if instance is None:
        return StudentMaster.objects.create(
            register_number=cleaned_data['register_number'],
            course_code=cleaned_data['course_code'],
            packet=cleaned_data['packet'],
        )
    instance.register_number = cleaned_data['register_number']
    instance.course_code = cleaned_data['course_code']
    instance.packet = cleaned_data['packet']
    instance.save()
    return instance
