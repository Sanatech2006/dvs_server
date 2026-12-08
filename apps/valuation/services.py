"""Domain services for packets, PDF answer script upload validation, examiner assignment, and evaluation."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from pypdf import PdfReader

from apps.academics.models import CourseMaster, Examination, StudentMaster
from apps.accounts.models import StaffMaster
from apps.valuation.models import (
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

MAX_PDF_BYTES = 25 * 1024 * 1024  # 25 MB per answer script PDF

PACKET_TEMPLATE_COLUMNS = [
    {
        'name': 'packet_number',
        'required': True,
        'description': 'Unique packet number (up to 50 characters, e.g. PKT-CS301-01).',
        'example': 'PKT-CS301-01',
        'width': 24,
    },
    {
        'name': 'course_code',
        'required': True,
        'description': 'Existing Course Code from Course Master.',
        'example': 'CS301',
        'width': 18,
    },
    {
        'name': 'department_code',
        'required': True,
        'description': 'Department Code matching the Course Master entry.',
        'example': 'CSE',
        'width': 20,
    },
    {
        'name': 'template_name',
        'required': True,
        'description': 'Existing active Question Template Name.',
        'example': 'UG 75 Marks Pattern',
        'width': 26,
    },
    {
        'name': 'number_of_answer_scripts',
        'required': True,
        'description': 'Positive integer (>= 1) specifying expected scripts in this packet.',
        'example': '25',
        'width': 26,
        'text_format': False,
    },
    {
        'name': 'examination_name',
        'required': False,
        'description': 'Optional Examination name matching Examination table.',
        'example': 'Nov/Dec 2026',
        'width': 24,
    },
]

PACKET_HEADER_ALIASES = {
    'packetnumber': 'packet_number',
    'packet': 'packet_number',
    'coursecode': 'course_code',
    'departmentcode': 'department_code',
    'department': 'department_code',
    'templatename': 'template_name',
    'template': 'template_name',
    'numberofanswerscripts': 'number_of_answer_scripts',
    'script_count': 'number_of_answer_scripts',
    'scripts': 'number_of_answer_scripts',
    'examinationname': 'examination_name',
    'examination': 'examination_name',
}


def validate_packet_payload(
    raw_data: dict[str, Any],
    *,
    instance: PacketMaster | None = None,
    seen_packets: dict[str, int] | None = None,
    row_number: int | None = None,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Validate PacketMaster fields consistently for manual CRUD and Excel import."""
    errors: dict[str, list[str]] = {}

    packet_number = str(raw_data.get('packet_number') or '').strip()
    if not packet_number:
        errors.setdefault('packet_number', []).append('Packet Number is required.')
    elif len(packet_number) > 50:
        errors.setdefault('packet_number', []).append('Packet Number must be at most 50 characters.')
    else:
        dup_qs = PacketMaster.objects.filter(packet_number__iexact=packet_number)
        if instance is not None:
            dup_qs = dup_qs.exclude(pk=instance.pk)
        if dup_qs.exists():
            errors.setdefault('packet_number', []).append(
                f"Duplicate Packet Number: '{packet_number}' already exists."
            )
        if seen_packets is not None:
            key = packet_number.lower()
            if key in seen_packets:
                errors.setdefault('packet_number', []).append(
                    f"Duplicate Packet Number '{packet_number}' in file (row {seen_packets[key]})."
                )
            elif row_number is not None and not errors.get('packet_number'):
                seen_packets[key] = row_number

    # Resolve CourseMaster either by course id or (course_code + optional department_code)
    course_obj: CourseMaster | None = None
    course_id = raw_data.get('course') or raw_data.get('course_id')
    course_code = str(raw_data.get('course_code') or '').strip().upper()
    dept_code = str(raw_data.get('department_code') or '').strip().upper()

    if course_id not in (None, ''):
        if isinstance(course_id, CourseMaster):
            course_obj = course_id
        else:
            course_obj = CourseMaster.objects.filter(pk=course_id).first()
            if course_obj is None:
                errors.setdefault('course', []).append('Selected course does not exist.')
    elif course_code:
        qs = CourseMaster.objects.filter(course_code__iexact=course_code)
        if dept_code:
            qs = qs.filter(department_code__iexact=dept_code)
        matches = list(qs[:2])
        if len(matches) == 1:
            course_obj = matches[0]
        elif len(matches) == 0:
            errors.setdefault('course_code', []).append(
                f"Course '{course_code}'"
                + (f" in department '{dept_code}'" if dept_code else '')
                + ' was not found in Course Master.'
            )
        else:
            errors.setdefault('department_code', []).append(
                f"Multiple courses match '{course_code}'. Please specify department_code."
            )
    else:
        errors.setdefault('course', []).append('Course is required.')

    # Resolve QuestionTemplateMaster either by template id or template_name
    template_obj: QuestionTemplateMaster | None = None
    template_id = raw_data.get('template') or raw_data.get('template_id')
    template_name = str(raw_data.get('template_name') or '').strip()

    if template_id not in (None, ''):
        if isinstance(template_id, QuestionTemplateMaster):
            template_obj = template_id
        else:
            template_obj = QuestionTemplateMaster.objects.filter(pk=template_id).first()
            if template_obj is None:
                errors.setdefault('template', []).append('Selected question template does not exist.')
    elif template_name:
        template_obj = QuestionTemplateMaster.objects.filter(template_name__iexact=template_name).first()
        if template_obj is None:
            errors.setdefault('template_name', []).append(
                f"Question Template '{template_name}' was not found."
            )
    else:
        errors.setdefault('template', []).append('Question Template is required.')

    # Resolve optional Examination
    exam_obj: Examination | None = None
    exam_id = raw_data.get('examination') or raw_data.get('examination_id')
    exam_name = str(raw_data.get('examination_name') or '').strip()
    if exam_id not in (None, ''):
        if isinstance(exam_id, Examination):
            exam_obj = exam_id
        else:
            exam_obj = Examination.objects.filter(pk=exam_id).first()
            if exam_obj is None:
                errors.setdefault('examination', []).append('Selected examination does not exist.')
    elif exam_name:
        exam_obj = Examination.objects.filter(examination_name__iexact=exam_name).first()
        if exam_obj is None:
            errors.setdefault('examination_name', []).append(
                f"Examination '{exam_name}' was not found."
            )

    raw_count = raw_data.get('number_of_answer_scripts')
    scripts_count: int | None = None
    if raw_count in (None, ''):
        errors.setdefault('number_of_answer_scripts', []).append('Number of answer scripts is required.')
    else:
        try:
            text = str(raw_count).strip()
            if '.' in text:
                fval = float(text)
                if not fval.is_integer():
                    raise ValueError('Not an integer')
                scripts_count = int(fval)
            else:
                scripts_count = int(text)
            if scripts_count < 1:
                errors.setdefault('number_of_answer_scripts', []).append(
                    'Number of answer scripts must be at least 1.'
                )
        except (ValueError, TypeError):
            errors.setdefault('number_of_answer_scripts', []).append(
                'Number of answer scripts must be a positive whole integer.'
            )

    if instance is not None and scripts_count is not None:
        existing_students = instance.students.count()
        existing_uploads = instance.answer_scripts.count()
        min_required = max(existing_students, existing_uploads)
        if scripts_count < min_required:
            errors.setdefault('number_of_answer_scripts', []).append(
                f'Cannot reduce script count below {min_required} (existing students/uploads in this packet).'
            )

    cleaned = {
        'packet_number': packet_number,
        'course': course_obj,
        'template': template_obj,
        'examination': exam_obj,
        'number_of_answer_scripts': scripts_count,
    }
    return cleaned, errors


def validate_pdf_file(uploaded_file) -> tuple[bool, str, int]:
    """
    Validate that an uploaded file is a genuine, non-empty, readable PDF document.

    Returns (is_valid, error_message, size_bytes).
    """
    if uploaded_file is None:
        return False, 'No file provided.', 0

    filename = Path(getattr(uploaded_file, 'name', '') or '').name
    if not filename.lower().endswith('.pdf'):
        return False, f"Invalid file extension for '{filename}': only .pdf files are allowed.", 0

    declared_size = getattr(uploaded_file, 'size', None)
    if isinstance(declared_size, int) and declared_size > MAX_PDF_BYTES:
        return (
            False,
            f"PDF file '{filename}' exceeds the 25 MB size limit.",
            declared_size,
        )

    raw_bytes = uploaded_file.read()
    if hasattr(uploaded_file, 'seek'):
        uploaded_file.seek(0)

    size_bytes = len(raw_bytes)
    if size_bytes == 0:
        return False, f"Invalid PDF file '{filename}': the file is empty (0 bytes).", 0
    if size_bytes > MAX_PDF_BYTES:
        return (
            False,
            f"PDF file '{filename}' exceeds the 25 MB size limit.",
            size_bytes,
        )

    if b'%PDF-' not in raw_bytes[:1024]:
        return (
            False,
            f"Invalid PDF file '{filename}': file content does not have a valid PDF header.",
            size_bytes,
        )

    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        if len(reader.pages) < 1:
            return False, f"Invalid PDF file '{filename}': PDF contains 0 pages.", size_bytes
    except Exception:
        return (
            False,
            f"Invalid PDF file '{filename}': corrupted or unreadable PDF structure.",
            size_bytes,
        )

    return True, '', size_bytes


def evaluate_script_uploads(
    *,
    packet: PacketMaster,
    files: list[Any],
    mode: str = 'BULK',
    target_student: StudentMaster | None = None,
) -> dict[str, Any]:
    """
    Validate candidate answer script PDF files against a PacketMaster and StudentMaster.

    Never writes files or database records during evaluation.
    """
    mode_norm = (mode or 'BULK').strip().upper()
    if mode_norm not in ('BULK', 'INDIVIDUAL'):
        mode_norm = 'BULK'

    packet_students = list(packet.students.all().order_by('register_number'))
    packet_student_by_reg = {s.register_number.strip().lower(): s for s in packet_students}

    existing_uploads_qs = AnswerScriptUpload.objects.filter(packet=packet).select_related('student')
    already_uploaded_reg_lower = {u.student.register_number.strip().lower() for u in existing_uploads_qs}
    already_uploaded_count = len(already_uploaded_reg_lower)
    remaining_capacity = max(0, packet.number_of_answer_scripts - already_uploaded_count)

    seen_in_batch: set[str] = set()
    accepted_valid_count = 0
    rows: list[dict[str, Any]] = []

    for idx, f in enumerate(files):
        raw_name = getattr(f, 'name', '') or ''
        clean_filename = Path(raw_name).name.strip()
        stem = Path(clean_filename).stem.strip() if clean_filename else ''

        errors: list[str] = []
        matched_student: StudentMaster | None = None

        # 1. Basic filename check
        if not clean_filename or not clean_filename.lower().endswith('.pdf'):
            errors.append(
                f"Incorrect filename '{clean_filename}': file must be named '<RegisterNumber>.pdf'."
            )
        elif not stem or any(ch in stem for ch in ('/', '\\', ':', '*', '?', '"', '<', '>', '|')):
            errors.append(
                f"Incorrect filename '{clean_filename}': filename must match a valid Register Number."
            )

        # 2. Target student check in Individual Upload mode
        if mode_norm == 'INDIVIDUAL' and target_student is not None and stem:
            if stem.lower() != target_student.register_number.strip().lower():
                errors.append(
                    f"Incorrect filename '{clean_filename}': selected student '{target_student.register_number}' "
                    f"requires filename '{target_student.register_number}.pdf'."
                )

        # 3. Validate PDF integrity
        pdf_ok, pdf_err, size_bytes = validate_pdf_file(f)
        if not pdf_ok and pdf_err:
            errors.append(pdf_err)

        # 4. Student Master & Packet validation
        if stem:
            stem_lower = stem.lower()
            if stem_lower in packet_student_by_reg:
                matched_student = packet_student_by_reg[stem_lower]
                if matched_student.course_code.strip().upper() != packet.course.course_code.strip().upper():
                    errors.append(
                        f"Course mismatch: Student '{matched_student.register_number}' has course "
                        f"'{matched_student.course_code}', whereas Packet '{packet.packet_number}' is for "
                        f"'{packet.course.course_code}'."
                    )
            else:
                other_records = list(
                    StudentMaster.objects.filter(register_number__iexact=stem)
                    .values_list('packet_id', flat=True)
                    .distinct()
                )
                if other_records:
                    other_pkts = ', '.join(other_records)
                    errors.append(
                        f'Register Number {stem} does not belong to Packet Number {packet.packet_number} '
                        f'(registered in Packet {other_pkts}). Please verify the student and packet details.'
                    )
                else:
                    errors.append(
                        f"Student not found: Register Number '{stem}' does not exist in Student Master."
                    )

            # 5. Duplicate checks (batch + DB)
            if stem_lower in seen_in_batch:
                errors.append(
                    f"Duplicate upload in batch: '{clean_filename}' was selected multiple times."
                )
            elif stem_lower in already_uploaded_reg_lower:
                errors.append(
                    f"Duplicate script upload: Answer script for Register Number '{stem}' in "
                    f"Packet '{packet.packet_number}' has already been uploaded."
                )

            seen_in_batch.add(stem_lower)

        # 6. Capacity guard
        if not errors and matched_student is not None:
            if accepted_valid_count >= remaining_capacity:
                errors.append(
                    f"Incorrect script count: Packet '{packet.packet_number}' allows {packet.number_of_answer_scripts} "
                    f"script(s) ({already_uploaded_count} already uploaded); capacity exceeded."
                )
            else:
                accepted_valid_count += 1

        is_valid = len(errors) == 0
        rows.append({
            'file_index': idx,
            'register_number': matched_student.register_number if matched_student else (stem or '-'),
            'filename': clean_filename or '(unnamed)',
            'packet_number': packet.packet_number,
            'course_code': packet.course.course_code,
            'course_title': packet.course.course_title,
            'validation_status': 'Valid' if is_valid else 'Invalid',
            'is_valid': is_valid,
            'error_message': ' '.join(errors),
            'errors': errors,
            'student_id': matched_student.id if matched_student else None,
            'file_size_bytes': size_bytes,
        })

    valid_regs_in_batch = {
        r['register_number'].strip().lower()
        for r in rows
        if r['is_valid'] and r['student_id'] is not None
    }
    covered_regs = already_uploaded_reg_lower | valid_regs_in_batch
    missing_register_numbers = [
        s.register_number
        for s in packet_students
        if s.register_number.strip().lower() not in covered_regs
    ]

    unregistered_slots = max(0, packet.number_of_answer_scripts - len(packet_students))
    count_mismatch = False
    packet_warnings: list[str] = []

    if mode_norm == 'BULK':
        if len(files) != remaining_capacity or accepted_valid_count != remaining_capacity:
            count_mismatch = True
            packet_warnings.append(
                f"Incorrect script count: Packet '{packet.packet_number}' expects {remaining_capacity} "
                f"remaining script(s) (total {packet.number_of_answer_scripts}), received {len(files)} file(s) "
                f"({accepted_valid_count} valid)."
            )
    if missing_register_numbers:
        packet_warnings.append(
            f"Missing answer scripts ({len(missing_register_numbers)}): "
            f"{', '.join(missing_register_numbers[:10])}"
            + ('...' if len(missing_register_numbers) > 10 else '.')
        )
    if unregistered_slots > 0:
        packet_warnings.append(
            f'{unregistered_slots} student slot(s) in Packet {packet.packet_number} are not yet registered in Student Master.'
        )

    return {
        'mode': mode_norm,
        'packet': {
            'id': packet.id,
            'packet_number': packet.packet_number,
            'course_code': packet.course.course_code,
            'course_title': packet.course.course_title,
            'department_code': packet.course.department_code,
            'number_of_answer_scripts': packet.number_of_answer_scripts,
            'registered_students_count': len(packet_students),
            'already_uploaded_count': already_uploaded_count,
            'remaining_count': remaining_capacity,
        },
        'total_files': len(rows),
        'valid_count': accepted_valid_count,
        'invalid_count': len(rows) - accepted_valid_count,
        'count_mismatch': count_mismatch,
        'missing_scripts': missing_register_numbers,
        'packet_warnings': packet_warnings,
        'rows': rows,
    }


def persist_valid_script_uploads(
    *,
    packet: PacketMaster,
    files: list[Any],
    user,
    mode: str = 'BULK',
    target_student: StudentMaster | None = None,
) -> dict[str, Any]:
    """
    Validate and save ONLY valid PDF answer scripts atomically.

    Invalid files are never written to disk or database.
    """
    evaluation = evaluate_script_uploads(
        packet=packet,
        files=files,
        mode=mode,
        target_student=target_student,
    )

    valid_rows = [r for r in evaluation['rows'] if r['is_valid']]
    invalid_rows = [r for r in evaluation['rows'] if not r['is_valid']]

    if not valid_rows:
        return {
            'uploaded_count': 0,
            'rejected_count': len(invalid_rows),
            'uploaded_scripts': [],
            'rejected_files': invalid_rows,
            'evaluation': evaluation,
        }

    saved_paths: list[Path] = []
    uploaded_scripts: list[dict[str, Any]] = []

    try:
        with transaction.atomic():
            # Lock packet row to prevent concurrent uploads exceeding capacity
            locked_packet = PacketMaster.objects.select_for_update().get(pk=packet.pk)
            current_uploads = AnswerScriptUpload.objects.filter(packet=locked_packet).count()
            remaining = max(0, locked_packet.number_of_answer_scripts - current_uploads)

            for row in valid_rows:
                if len(uploaded_scripts) >= remaining:
                    invalid_rows.append({
                        **row,
                        'validation_status': 'Invalid',
                        'is_valid': False,
                        'error_message': (
                            f"Incorrect script count: Packet '{locked_packet.packet_number}' reached "
                            f"its maximum script count of {locked_packet.number_of_answer_scripts}."
                        ),
                    })
                    continue

                student = StudentMaster.objects.get(pk=row['student_id'])
                if AnswerScriptUpload.objects.filter(packet=locked_packet, student=student).exists():
                    invalid_rows.append({
                        **row,
                        'validation_status': 'Invalid',
                        'is_valid': False,
                        'error_message': (
                            f"Duplicate script upload: Answer script for Register Number "
                            f"'{student.register_number}' is already uploaded."
                        ),
                    })
                    continue

                file_obj = files[row['file_index']]
                if hasattr(file_obj, 'seek'):
                    file_obj.seek(0)

                script = AnswerScriptUpload.objects.create(
                    packet=locked_packet,
                    student=student,
                    answer_script_pdf=file_obj,
                    original_filename=row['filename'],
                    file_size_bytes=row['file_size_bytes'],
                    uploaded_by=user,
                    evaluation_status=AnswerScriptUpload.EvaluationStatus.PENDING,
                )
                saved_paths.append(Path(script.answer_script_pdf.path))

                AuditLog.objects.create(
                    answer_script=script,
                    performed_by=user,
                    action=AuditLog.Action.SCRIPT_UPLOADED,
                    remarks=f"Uploaded answer script '{row['filename']}' for Packet {locked_packet.packet_number}.",
                )

                uploaded_scripts.append({
                    'id': script.id,
                    'register_number': student.register_number,
                    'filename': row['filename'],
                    'packet_number': locked_packet.packet_number,
                    'evaluation_status': script.evaluation_status,
                })
    except Exception:
        # Rollback orphan files on storage if DB transaction failed
        for p in saved_paths:
            if p.exists():
                p.unlink(missing_ok=True)
        raise

    # Refresh remaining missing students after upload
    uploaded_regs = set(
        AnswerScriptUpload.objects.filter(packet=packet)
        .values_list('student__register_number', flat=True)
    )
    uploaded_regs_lower = {r.strip().lower() for r in uploaded_regs}
    missing_after = [
        s.register_number
        for s in packet.students.all().order_by('register_number')
        if s.register_number.strip().lower() not in uploaded_regs_lower
    ]

    return {
        'uploaded_count': len(uploaded_scripts),
        'rejected_count': len(invalid_rows),
        'uploaded_scripts': uploaded_scripts,
        'rejected_files': invalid_rows,
        'packet_summary': {
            'packet_number': packet.packet_number,
            'expected_scripts': packet.number_of_answer_scripts,
            'total_uploaded': len(uploaded_regs),
            'remaining_to_upload': max(0, packet.number_of_answer_scripts - len(uploaded_regs)),
            'missing_scripts': missing_after,
        },
    }


@transaction.atomic
def assign_scripts_to_examiner(
    *,
    staff: StaffMaster,
    packet: PacketMaster,
    mode: str,
    script_ids: list[int] | None,
    assigned_by,
    remarks: str = '',
) -> dict[str, Any]:
    """
    Assign either an entire packet's eligible scripts or selected scripts to a StaffMaster examiner.

    Validates department match, script upload existence, and prevents duplicate active assignments.
    """
    staff_dept = staff.department_code.strip().upper()
    packet_dept = packet.course.department_code.strip().upper()
    if staff_dept != packet_dept:
        raise ValueError(
            f"Department mismatch: Examiner '{staff.staff_id} - {staff.staff_name}' belongs to "
            f"department '{staff.department_code}', whereas Packet '{packet.packet_number}' belongs to "
            f"department '{packet.course.department_code}'."
        )

    mode_norm = (mode or 'SELECTED').strip().upper()
    if mode_norm not in ('PACKET', 'SELECTED'):
        raise ValueError("Assignment mode must be either 'PACKET' or 'SELECTED'.")

    active_exists = ExaminerAssignment.objects.filter(
        answer_script=OuterRef('pk'),
        is_active=True,
    )

    if mode_norm == 'PACKET':
        all_uploaded = list(
            AnswerScriptUpload.objects.select_for_update()
            .filter(packet=packet)
            .annotate(has_active_assignment=Exists(active_exists))
            .select_related('student')
            .order_by('student__register_number')
        )
        if not all_uploaded:
            raise ValueError(
                f"Packet '{packet.packet_number}' has no uploaded answer scripts yet. "
                f'Please upload answer scripts before assigning.'
            )
        target_scripts = [s for s in all_uploaded if not s.has_active_assignment]
        if not target_scripts:
            raise ValueError(
                f"All uploaded answer scripts in Packet '{packet.packet_number}' are already actively assigned."
            )
    else:
        clean_ids = [int(sid) for sid in (script_ids or [])]
        if not clean_ids:
            raise ValueError('Please select at least one uploaded answer script to assign.')

        found_scripts = list(
            AnswerScriptUpload.objects.select_for_update()
            .filter(id__in=clean_ids)
            .annotate(has_active_assignment=Exists(active_exists))
            .select_related('student', 'packet', 'packet__course')
            .order_by('student__register_number')
        )
        if len(found_scripts) != len(set(clean_ids)):
            raise ValueError('One or more selected answer scripts do not exist or were not uploaded.')

        wrong_packet = [s.student.register_number for s in found_scripts if s.packet_id != packet.id]
        if wrong_packet:
            raise ValueError(
                f"Selected script(s) {', '.join(wrong_packet)} do not belong to Packet '{packet.packet_number}'."
            )

        already_assigned = [s.student.register_number for s in found_scripts if s.has_active_assignment]
        if already_assigned:
            raise ValueError(
                f"Duplicate active assignment prevented: Register Number(s) {', '.join(already_assigned)} "
                f'are already actively assigned to an examiner.'
            )
        target_scripts = found_scripts

    created_assignments: list[ExaminerAssignment] = []
    for script in target_scripts:
        try:
            assignment = ExaminerAssignment.objects.create(
                answer_script=script,
                packet=packet,
                staff=staff,
                examiner=staff.user,
                assigned_by=assigned_by,
                assignment_mode=mode_norm,
                is_active=True,
                remarks=remarks.strip(),
            )
        except IntegrityError as exc:
            raise ValueError(
                f"Script '{script.student.register_number}' is already actively assigned."
            ) from exc

        AuditLog.objects.create(
            answer_script=script,
            performed_by=assigned_by,
            action=AuditLog.Action.ASSIGNED,
            remarks=(
                f"Assigned to examiner {staff.staff_id} ({staff.staff_name}) "
                f"via {mode_norm} mode."
                + (f' Notes: {remarks.strip()}' if remarks.strip() else '')
            ),
        )
        created_assignments.append(assignment)

    return {
        'assigned_count': len(created_assignments),
        'mode': mode_norm,
        'packet_number': packet.packet_number,
        'staff_id': staff.staff_id,
        'staff_name': staff.staff_name,
        'department_code': staff.department_code,
        'message': (
            f"Successfully assigned {len(created_assignments)} answer script(s) "
            f"from Packet '{packet.packet_number}' to {staff.staff_id} ({staff.staff_name})."
        ),
        'assigned_register_numbers': [a.answer_script.student.register_number for a in created_assignments],
    }


@transaction.atomic
def unassign_script_assignment(
    *,
    assignment: ExaminerAssignment,
    performed_by,
    remarks: str = '',
) -> ExaminerAssignment:
    """Deactivate an active script assignment while preserving full assignment history."""
    if not assignment.is_active:
        raise ValueError('This assignment is already inactive.')

    if assignment.answer_script.evaluation_status == AnswerScriptUpload.EvaluationStatus.SUBMITTED:
        raise ValueError(
            f"Cannot unassign script '{assignment.answer_script.student.register_number}' "
            f'because its evaluation has already been submitted.'
        )

    assignment.is_active = False
    assignment.unassigned_at = timezone.now()
    assignment.unassigned_by = performed_by
    if remarks.strip():
        assignment.remarks = (
            f'{assignment.remarks}\nUnassigned: {remarks.strip()}'.strip()
            if assignment.remarks
            else f'Unassigned: {remarks.strip()}'
        )
    assignment.save(update_fields=['is_active', 'unassigned_at', 'unassigned_by', 'remarks', 'updated_at'])

    AuditLog.objects.create(
        answer_script=assignment.answer_script,
        performed_by=performed_by,
        action=AuditLog.Action.UNASSIGNED,
        remarks=f'Unassigned from examiner {assignment.staff.staff_id} ({assignment.staff.staff_name}).',
    )
    return assignment


def _parse_whole_mark(raw_mark: Any, question_number: str) -> int:
    """Parse and validate a mark entry strictly as a whole integer."""
    if isinstance(raw_mark, (bool, float)):
        raise ValueError(f'Marks for {question_number} must be a whole number without decimal places.')
    if isinstance(raw_mark, int):
        return raw_mark
    text = str(raw_mark).strip()
    if not re.fullmatch(r'-?\d+', text):
        raise ValueError(f'Marks for {question_number} must be a whole number without decimal places.')
    return int(text)


@transaction.atomic
def save_examiner_marks(
    *,
    answer_script: AnswerScriptUpload,
    marks_items: list[dict[str, Any]],
    performed_by,
    submit: bool = False,
    remarks: str = '',
) -> dict[str, Any]:
    """Save per-question marks (draft or final submit) and recompute LOT/MOT/HOT EvaluationSummary."""
    if answer_script.evaluation_status == AnswerScriptUpload.EvaluationStatus.SUBMITTED:
        raise ValueError('This answer script evaluation has already been submitted and locked.')

    template_details = {
        d.id: d
        for d in QuestionTemplateDetail.objects.filter(template=answer_script.packet.template)
    }
    if not template_details:
        raise ValueError('No question template details are defined for this packet.')

    seen_detail_ids: set[int] = set()
    parsed_marks: list[tuple[QuestionTemplateDetail, int | None]] = []
    for item in marks_items:
        detail_id = int(item['template_detail_id'])
        if detail_id not in template_details:
            raise ValueError(f'Question template detail ID {detail_id} does not belong to this packet template.')
        if detail_id in seen_detail_ids:
            raise ValueError(f'Duplicate mark entry for question detail ID {detail_id}.')
        seen_detail_ids.add(detail_id)

        detail = template_details[detail_id]
        raw_mark = item.get('marks_obtained')
        if raw_mark in (None, ''):
            parsed_marks.append((detail, None))
            continue
        mark_val = _parse_whole_mark(raw_mark, detail.question_number)
        if mark_val < 0:
            raise ValueError(f'Marks for {detail.question_number} cannot be negative.')
        if mark_val > detail.marks_per_question:
            raise ValueError(
                f'Marks for {detail.question_number} ({mark_val}) cannot exceed maximum ({detail.marks_per_question}).'
            )
        parsed_marks.append((detail, mark_val))

    if submit:
        compulsory_ids = {d.id for d in template_details.values() if d.is_compulsory}
        provided_non_null = {
            detail.id
            for detail, mark_val in parsed_marks
            if mark_val is not None
        }
        missing_compulsory = [
            template_details[cid].question_number
            for cid in compulsory_ids
            if cid not in provided_non_null
        ]
        if missing_compulsory:
            raise ValueError(
                f"Cannot submit evaluation: missing marks for compulsory question(s): {', '.join(sorted(missing_compulsory))}."
            )

    for detail, mark_val in parsed_marks:
        if mark_val is None:
            StudentMark.objects.filter(answer_script=answer_script, template_detail=detail).delete()
            continue
        StudentMark.objects.update_or_create(
            answer_script=answer_script,
            template_detail=detail,
            defaults={'marks_obtained': mark_val},
        )

    # Recompute EvaluationSummary
    saved_marks = list(
        StudentMark.objects.filter(answer_script=answer_script).select_related('template_detail')
    )
    lot_total = sum(
        (m.marks_obtained for m in saved_marks if m.template_detail.category == QuestionTemplateDetail.Category.LOT),
        0,
    )
    mot_total = sum(
        (m.marks_obtained for m in saved_marks if m.template_detail.category == QuestionTemplateDetail.Category.MOT),
        0,
    )
    hot_total = sum(
        (m.marks_obtained for m in saved_marks if m.template_detail.category == QuestionTemplateDetail.Category.HOT),
        0,
    )
    grand_total = lot_total + mot_total + hot_total

    now = timezone.now()
    if submit:
        answer_script.evaluation_status = AnswerScriptUpload.EvaluationStatus.SUBMITTED
        answer_script.submitted_at = now
    else:
        answer_script.evaluation_status = AnswerScriptUpload.EvaluationStatus.IN_PROGRESS
    answer_script.save(update_fields=['evaluation_status', 'submitted_at', 'updated_at'])

    summary, _ = EvaluationSummary.objects.update_or_create(
        answer_script=answer_script,
        defaults={
            'lot_total': lot_total,
            'mot_total': mot_total,
            'hot_total': hot_total,
            'grand_total': grand_total,
            'submitted_at': now if submit else None,
        },
    )

    AuditLog.objects.create(
        answer_script=answer_script,
        performed_by=performed_by,
        action=AuditLog.Action.SUBMITTED if submit else AuditLog.Action.DRAFT_SAVED,
        remarks=remarks.strip() or (
            f'Submitted final evaluation (Grand Total: {grand_total}).'
            if submit
            else f'Saved evaluation draft (Current Total: {grand_total}).'
        ),
    )

    return {
        'answer_script_id': answer_script.id,
        'evaluation_status': answer_script.evaluation_status,
        'submitted_at': answer_script.submitted_at,
        'lot_total': int(summary.lot_total),
        'mot_total': int(summary.mot_total),
        'hot_total': int(summary.hot_total),
        'grand_total': int(summary.grand_total),
    }


COURSE_MATERIAL_DOC_LABELS = {
    CourseQuestionMaterial.DocumentType.QUESTION_PAPER: 'Question Paper',
    CourseQuestionMaterial.DocumentType.ANSWER_KEY: 'Answer Key',
}


def _delete_storage_file_safe(storage, file_name: str) -> None:
    """Safely remove a file from Django storage if it exists."""
    if not file_name:
        return
    try:
        if storage.exists(file_name):
            storage.delete(file_name)
    except Exception:
        pass


def get_examiner_active_assignments_queryset(user):
    """Return active ExaminerAssignment queryset scoped to the given user."""
    return (
        ExaminerAssignment.objects.filter(is_active=True)
        .filter(Q(examiner=user) | Q(staff__user=user))
    )


def get_examiner_assigned_course_ids(user) -> list[int]:
    """Return distinct CourseMaster IDs actively assigned to an examiner user."""
    return list(
        get_examiner_active_assignments_queryset(user)
        .values_list('packet__course_id', flat=True)
        .distinct()
    )


def is_examiner_assigned_to_course(user, course_id: int) -> bool:
    """Return True if the examiner has at least one active assignment for the given course."""
    return (
        get_examiner_active_assignments_queryset(user)
        .filter(packet__course_id=course_id)
        .exists()
    )


def upsert_course_material(
    *,
    course: CourseMaster,
    question_paper_file: Any = None,
    answer_key_file: Any = None,
    user: Any = None,
) -> tuple[CourseQuestionMaterial, bool]:
    """
    Validate and atomically upload/replace a course's Question Paper and/or Answer Key PDFs.

    Returns (material_instance, created).
    """
    if question_paper_file is None and answer_key_file is None:
        raise ValueError('Please select at least one PDF file (Question Paper or Answer Key) to upload.')

    validated_uploads: list[tuple[str, Any, str, int]] = []
    if question_paper_file is not None:
        ok, err, size_bytes = validate_pdf_file(question_paper_file)
        if not ok:
            raise ValueError(f'Question Paper validation failed: {err}')
        orig_name = Path(getattr(question_paper_file, 'name', '') or 'question_paper.pdf').name.strip()
        validated_uploads.append(('question_paper', question_paper_file, orig_name, size_bytes))

    if answer_key_file is not None:
        ok, err, size_bytes = validate_pdf_file(answer_key_file)
        if not ok:
            raise ValueError(f'Answer Key validation failed: {err}')
        orig_name = Path(getattr(answer_key_file, 'name', '') or 'answer_key.pdf').name.strip()
        validated_uploads.append(('answer_key', answer_key_file, orig_name, size_bytes))

    new_saved_paths: list[Path] = []
    obsolete_files: list[tuple[Any, str]] = []
    created = False

    try:
        with transaction.atomic():
            material = (
                CourseQuestionMaterial.objects.select_for_update()
                .filter(course=course)
                .first()
            )
            if material is None:
                material = CourseQuestionMaterial(course=course)
                created = True

            now = timezone.now()
            for doc_type, file_obj, orig_name, size_bytes in validated_uploads:
                if hasattr(file_obj, 'seek'):
                    file_obj.seek(0)
                if doc_type == CourseQuestionMaterial.DocumentType.QUESTION_PAPER:
                    if material.question_paper_file and material.question_paper_file.name:
                        obsolete_files.append(
                            (material.question_paper_file.storage, material.question_paper_file.name)
                        )
                    material.question_paper_file = file_obj
                    material.question_paper_original_filename = orig_name[:255]
                    material.question_paper_size_bytes = size_bytes
                    material.question_paper_uploaded_by = user
                    material.question_paper_uploaded_at = now
                else:
                    if material.answer_key_file and material.answer_key_file.name:
                        obsolete_files.append(
                            (material.answer_key_file.storage, material.answer_key_file.name)
                        )
                    material.answer_key_file = file_obj
                    material.answer_key_original_filename = orig_name[:255]
                    material.answer_key_size_bytes = size_bytes
                    material.answer_key_uploaded_by = user
                    material.answer_key_uploaded_at = now

            material.save()

            for doc_type, *_ in validated_uploads:
                field_obj = (
                    material.question_paper_file
                    if doc_type == CourseQuestionMaterial.DocumentType.QUESTION_PAPER
                    else material.answer_key_file
                )
                if field_obj:
                    try:
                        local_path = field_obj.path
                    except NotImplementedError:
                        local_path = None
                    if local_path:
                        new_saved_paths.append(Path(local_path))

            if obsolete_files:
                files_to_remove = list(obsolete_files)
                transaction.on_commit(
                    lambda: [
                        _delete_storage_file_safe(storage, fname)
                        for storage, fname in files_to_remove
                    ]
                )
    except Exception:
        for path in new_saved_paths:
            if path.exists():
                path.unlink(missing_ok=True)
        raise

    return material, created


def delete_course_material_document(
    *,
    material: CourseQuestionMaterial,
    doc_type: str,
) -> dict[str, Any]:
    """Delete a single document (question_paper or answer_key) from a CourseQuestionMaterial."""
    if doc_type not in COURSE_MATERIAL_DOC_LABELS:
        raise ValueError("Invalid document type. Expected 'question_paper' or 'answer_key'.")

    with transaction.atomic():
        locked = CourseQuestionMaterial.objects.select_for_update().get(pk=material.pk)
        course_id = locked.course_id

        if doc_type == CourseQuestionMaterial.DocumentType.QUESTION_PAPER:
            if not locked.question_paper_file:
                raise ValueError('No Question Paper is currently uploaded for this course.')
            old_storage = locked.question_paper_file.storage
            old_name = locked.question_paper_file.name
            locked.question_paper_file = None
            locked.question_paper_original_filename = ''
            locked.question_paper_size_bytes = 0
            locked.question_paper_uploaded_by = None
            locked.question_paper_uploaded_at = None
        else:
            if not locked.answer_key_file:
                raise ValueError('No Answer Key is currently uploaded for this course.')
            old_storage = locked.answer_key_file.storage
            old_name = locked.answer_key_file.name
            locked.answer_key_file = None
            locked.answer_key_original_filename = ''
            locked.answer_key_size_bytes = 0
            locked.answer_key_uploaded_by = None
            locked.answer_key_uploaded_at = None

        material_deleted = not bool(locked.question_paper_file) and not bool(locked.answer_key_file)
        if material_deleted:
            locked.delete()
        else:
            locked.save()

        transaction.on_commit(lambda: _delete_storage_file_safe(old_storage, old_name))

    return {
        'deleted_document': doc_type,
        'material_deleted': material_deleted,
        'course_id': course_id,
    }


def delete_entire_course_material(*, material: CourseQuestionMaterial) -> int:
    """Delete a CourseQuestionMaterial record and clean up both physical PDF files."""
    with transaction.atomic():
        locked = CourseQuestionMaterial.objects.select_for_update().get(pk=material.pk)
        course_id = locked.course_id
        files_to_remove: list[tuple[Any, str]] = []
        if locked.question_paper_file and locked.question_paper_file.name:
            files_to_remove.append((locked.question_paper_file.storage, locked.question_paper_file.name))
        if locked.answer_key_file and locked.answer_key_file.name:
            files_to_remove.append((locked.answer_key_file.storage, locked.answer_key_file.name))
        locked.delete()
        if files_to_remove:
            transaction.on_commit(
                lambda: [
                    _delete_storage_file_safe(storage, fname)
                    for storage, fname in files_to_remove
                ]
            )
    return course_id
