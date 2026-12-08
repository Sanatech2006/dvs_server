"""Serializers for valuation templates, packets, answer scripts, assignments, and marks."""
from django.db import transaction
from rest_framework import serializers

from apps.academics.models import CourseMaster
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
from apps.valuation.services import validate_packet_payload


class WholeNumberField(serializers.IntegerField):
    """Integer field that strictly rejects decimal values and fractional strings."""

    default_error_messages = {
        'invalid': 'Marks must be a whole number without decimal places.',
    }

    def to_internal_value(self, data):
        if isinstance(data, (bool, float)):
            self.fail('invalid')
        if isinstance(data, str) and '.' in data:
            self.fail('invalid')
        return super().to_internal_value(data)


class QuestionTemplateDetailSerializer(serializers.ModelSerializer):
    """Serializer for individual question rows within a marking template."""

    marks_per_question = WholeNumberField(min_value=1)

    class Meta:
        model = QuestionTemplateDetail
        fields = [
            'id',
            'question_number',
            'category',
            'marks_per_question',
            'display_order',
            'is_compulsory',
        ]
        read_only_fields = ['id']


class QuestionTemplateMasterSerializer(serializers.ModelSerializer):
    """Serializer for QuestionTemplateMaster with nested question details."""

    total_marks = WholeNumberField(min_value=1)
    details = QuestionTemplateDetailSerializer(many=True, required=False)
    packets_count = serializers.SerializerMethodField()

    class Meta:
        model = QuestionTemplateMaster
        fields = [
            'id',
            'template_name',
            'description',
            'total_marks',
            'is_active',
            'details',
            'packets_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'packets_count', 'created_at', 'updated_at']

    def get_packets_count(self, obj: QuestionTemplateMaster) -> int:
        if hasattr(obj, 'annotated_packets_count'):
            return obj.annotated_packets_count
        return obj.packets.count()

    def validate(self, attrs):
        details = attrs.get('details')
        if details is not None:
            seen_q = set()
            for item in details:
                q_num = str(item.get('question_number') or '').strip()
                if not q_num:
                    raise serializers.ValidationError({'details': 'Question number cannot be blank.'})
                if q_num.lower() in seen_q:
                    raise serializers.ValidationError({'details': f"Duplicate question number '{q_num}'."})
                seen_q.add(q_num.lower())
                if int(item['marks_per_question']) <= 0:
                    raise serializers.ValidationError({'details': f'Marks for {q_num} must be greater than zero.'})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        details_data = validated_data.pop('details', [])
        template = QuestionTemplateMaster.objects.create(**validated_data)
        for idx, item in enumerate(details_data, start=1):
            QuestionTemplateDetail.objects.create(
                template=template,
                question_number=item['question_number'].strip(),
                category=item['category'],
                marks_per_question=item['marks_per_question'],
                display_order=item.get('display_order') or idx,
                is_compulsory=item.get('is_compulsory', True),
            )
        return template

    @transaction.atomic
    def update(self, instance, validated_data):
        details_data = validated_data.pop('details', None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()

        if details_data is not None:
            if instance.packets.filter(answer_scripts__marks__isnull=False).exists():
                raise serializers.ValidationError({
                    'details': 'Cannot replace template questions after marks have been entered on linked scripts.'
                })
            instance.details.all().delete()
            for idx, item in enumerate(details_data, start=1):
                QuestionTemplateDetail.objects.create(
                    template=instance,
                    question_number=item['question_number'].strip(),
                    category=item['category'],
                    marks_per_question=item['marks_per_question'],
                    display_order=item.get('display_order') or idx,
                    is_compulsory=item.get('is_compulsory', True),
                )
        return instance


class PacketMasterSerializer(serializers.ModelSerializer):
    """Serializer for PacketMaster including course & upload progress metadata."""

    course_code = serializers.CharField(source='course.course_code', read_only=True)
    course_title = serializers.CharField(source='course.course_title', read_only=True)
    department_code = serializers.CharField(source='course.department_code', read_only=True)
    year = serializers.IntegerField(source='course.year', read_only=True, allow_null=True)
    semester = serializers.IntegerField(source='course.semester', read_only=True, allow_null=True)
    template_name = serializers.CharField(source='template.template_name', read_only=True)
    examination_name = serializers.SerializerMethodField()
    uploaded_count = serializers.SerializerMethodField()
    remaining_count = serializers.SerializerMethodField()
    registered_students_count = serializers.SerializerMethodField()
    assigned_count = serializers.SerializerMethodField()
    unassigned_count = serializers.SerializerMethodField()

    class Meta:
        model = PacketMaster
        fields = [
            'id',
            'packet_number',
            'examination',
            'examination_name',
            'course',
            'course_code',
            'course_title',
            'department_code',
            'year',
            'semester',
            'template',
            'template_name',
            'number_of_answer_scripts',
            'registered_students_count',
            'uploaded_count',
            'remaining_count',
            'assigned_count',
            'unassigned_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'examination_name',
            'course_code',
            'course_title',
            'department_code',
            'year',
            'semester',
            'template_name',
            'registered_students_count',
            'uploaded_count',
            'remaining_count',
            'assigned_count',
            'unassigned_count',
            'created_at',
            'updated_at',
        ]

    def get_examination_name(self, obj: PacketMaster) -> str | None:
        return obj.examination.examination_name if obj.examination else None

    def get_registered_students_count(self, obj: PacketMaster) -> int:
        if hasattr(obj, 'annotated_students_count'):
            return obj.annotated_students_count
        return obj.students.count()

    def get_uploaded_count(self, obj: PacketMaster) -> int:
        if hasattr(obj, 'annotated_uploaded_count'):
            return obj.annotated_uploaded_count
        return obj.answer_scripts.count()

    def get_remaining_count(self, obj: PacketMaster) -> int:
        uploaded = self.get_uploaded_count(obj)
        return max(0, obj.number_of_answer_scripts - uploaded)

    def get_assigned_count(self, obj: PacketMaster) -> int:
        if hasattr(obj, 'annotated_assigned_count'):
            return obj.annotated_assigned_count
        return obj.examiner_assignments.filter(is_active=True).count()

    def get_unassigned_count(self, obj: PacketMaster) -> int:
        uploaded = self.get_uploaded_count(obj)
        assigned = self.get_assigned_count(obj)
        return max(0, uploaded - assigned)

    def validate(self, attrs):
        merged = {
            'packet_number': attrs.get('packet_number', self.instance.packet_number if self.instance else ''),
            'course': attrs.get('course', self.instance.course if self.instance else None),
            'template': attrs.get('template', self.instance.template if self.instance else None),
            'examination': attrs.get('examination', self.instance.examination if self.instance else None),
            'number_of_answer_scripts': attrs.get(
                'number_of_answer_scripts',
                self.instance.number_of_answer_scripts if self.instance else None,
            ),
        }
        cleaned, errors = validate_packet_payload(merged, instance=self.instance)
        if errors:
            raise serializers.ValidationError(errors)
        return cleaned


class AnswerScriptUploadSerializer(serializers.ModelSerializer):
    """Serializer for uploaded answer scripts including student, packet, and active assignment info."""

    register_number = serializers.CharField(source='student.register_number', read_only=True)
    packet_number = serializers.CharField(source='packet.packet_number', read_only=True)
    course_code = serializers.CharField(source='packet.course.course_code', read_only=True)
    course_title = serializers.CharField(source='packet.course.course_title', read_only=True)
    department_code = serializers.CharField(source='packet.course.department_code', read_only=True)
    filename = serializers.SerializerMethodField()
    is_assigned = serializers.SerializerMethodField()
    active_assignment = serializers.SerializerMethodField()
    grand_total = serializers.SerializerMethodField()

    class Meta:
        model = AnswerScriptUpload
        fields = [
            'id',
            'packet',
            'packet_number',
            'student',
            'register_number',
            'course_code',
            'course_title',
            'department_code',
            'filename',
            'original_filename',
            'file_size_bytes',
            'evaluation_status',
            'submitted_at',
            'is_assigned',
            'active_assignment',
            'grand_total',
            'created_at',
            'updated_at',
        ]

    def get_filename(self, obj: AnswerScriptUpload) -> str:
        if obj.original_filename:
            return obj.original_filename
        if obj.answer_script_pdf:
            return obj.answer_script_pdf.name.split('/')[-1]
        return ''

    def _get_active_assignment_obj(self, obj: AnswerScriptUpload) -> ExaminerAssignment | None:
        if hasattr(obj, 'prefetched_active_assignments'):
            items = obj.prefetched_active_assignments
            return items[0] if items else None
        return obj.assignments.select_related('staff').filter(is_active=True).first()

    def get_is_assigned(self, obj: AnswerScriptUpload) -> bool:
        return self._get_active_assignment_obj(obj) is not None

    def get_active_assignment(self, obj: AnswerScriptUpload) -> dict | None:
        active = self._get_active_assignment_obj(obj)
        if active is None:
            return None
        return {
            'id': active.id,
            'staff_pk': active.staff_id,
            'staff_id': active.staff.staff_id,
            'staff_name': active.staff.staff_name,
            'department_code': active.staff.department_code,
            'assignment_mode': active.assignment_mode,
            'assigned_date': active.assigned_date,
            'assigned_at': active.assigned_at,
        }

    def get_grand_total(self, obj: AnswerScriptUpload) -> int | None:
        try:
            summary = obj.evaluation_summary
            return int(summary.grand_total)
        except EvaluationSummary.DoesNotExist:
            return None


class ExaminerAssignmentHistorySerializer(serializers.ModelSerializer):
    """Serializer for script assignment history records."""

    register_number = serializers.CharField(source='answer_script.student.register_number', read_only=True)
    packet_number = serializers.CharField(source='packet.packet_number', read_only=True)
    course_code = serializers.CharField(source='packet.course.course_code', read_only=True)
    course_title = serializers.CharField(source='packet.course.course_title', read_only=True)
    department_code = serializers.CharField(source='packet.course.department_code', read_only=True)
    staff_id = serializers.CharField(source='staff.staff_id', read_only=True)
    staff_name = serializers.CharField(source='staff.staff_name', read_only=True)
    evaluation_status = serializers.CharField(source='answer_script.evaluation_status', read_only=True)
    assigned_by_username = serializers.SerializerMethodField()
    unassigned_by_username = serializers.SerializerMethodField()

    class Meta:
        model = ExaminerAssignment
        fields = [
            'id',
            'answer_script',
            'register_number',
            'packet',
            'packet_number',
            'course_code',
            'course_title',
            'department_code',
            'staff',
            'staff_id',
            'staff_name',
            'assignment_mode',
            'is_active',
            'assigned_date',
            'assigned_at',
            'assigned_by_username',
            'unassigned_at',
            'unassigned_by_username',
            'evaluation_status',
            'remarks',
        ]

    def get_assigned_by_username(self, obj: ExaminerAssignment) -> str | None:
        return obj.assigned_by.username if obj.assigned_by else None

    def get_unassigned_by_username(self, obj: ExaminerAssignment) -> str | None:
        return obj.unassigned_by.username if obj.unassigned_by else None


class AuditLogSerializer(serializers.ModelSerializer):
    """Serializer for script audit logs."""

    performed_by_username = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = ['id', 'action', 'performed_by_username', 'remarks', 'timestamp']

    def get_performed_by_username(self, obj: AuditLog) -> str | None:
        return obj.performed_by.username if obj.performed_by else None


class StudentMarkSerializer(serializers.ModelSerializer):
    """Serializer for per-question student marks."""

    question_number = serializers.CharField(source='template_detail.question_number', read_only=True)
    category = serializers.CharField(source='template_detail.category', read_only=True)
    max_marks = serializers.IntegerField(
        source='template_detail.marks_per_question',
        read_only=True,
    )
    marks_obtained = WholeNumberField(min_value=0)

    class Meta:
        model = StudentMark
        fields = ['id', 'template_detail', 'question_number', 'category', 'max_marks', 'marks_obtained']


class CourseMaterialOverviewSerializer(serializers.ModelSerializer):
    """Serialize a CourseMaster row alongside its uploaded Question Paper & Answer Key metadata."""

    course_id = serializers.IntegerField(source='id', read_only=True)
    material_id = serializers.SerializerMethodField()
    has_question_paper = serializers.SerializerMethodField()
    has_answer_key = serializers.SerializerMethodField()
    upload_status = serializers.SerializerMethodField()
    question_paper = serializers.SerializerMethodField()
    answer_key = serializers.SerializerMethodField()
    assigned_scripts_count = serializers.SerializerMethodField()
    packet_numbers = serializers.SerializerMethodField()
    material_updated_at = serializers.SerializerMethodField()

    class Meta:
        model = CourseMaster
        fields = [
            'id',
            'course_id',
            'material_id',
            'course_code',
            'course_title',
            'department_code',
            'year',
            'semester',
            'has_question_paper',
            'has_answer_key',
            'upload_status',
            'question_paper',
            'answer_key',
            'assigned_scripts_count',
            'packet_numbers',
            'material_updated_at',
            'created_at',
            'updated_at',
        ]

    def _get_material(self, obj: CourseMaster) -> CourseQuestionMaterial | None:
        try:
            return obj.question_material
        except CourseQuestionMaterial.DoesNotExist:
            return None

    def get_material_id(self, obj: CourseMaster) -> int | None:
        material = self._get_material(obj)
        return material.id if material else None

    def get_has_question_paper(self, obj: CourseMaster) -> bool:
        material = self._get_material(obj)
        return bool(material and material.question_paper_file)

    def get_has_answer_key(self, obj: CourseMaster) -> bool:
        material = self._get_material(obj)
        return bool(material and material.answer_key_file)

    def get_upload_status(self, obj: CourseMaster) -> str:
        has_qp = self.get_has_question_paper(obj)
        has_key = self.get_has_answer_key(obj)
        if has_qp and has_key:
            return 'COMPLETE'
        if has_qp or has_key:
            return 'PARTIAL'
        return 'NOT_UPLOADED'

    def get_question_paper(self, obj: CourseMaster) -> dict | None:
        material = self._get_material(obj)
        if not material or not material.question_paper_file:
            return None
        return {
            'filename': material.question_paper_original_filename or material.question_paper_file.name.split('/')[-1],
            'file_size_bytes': int(material.question_paper_size_bytes or 0),
            'uploaded_at': material.question_paper_uploaded_at,
            'uploaded_by_username': (
                material.question_paper_uploaded_by.username
                if material.question_paper_uploaded_by
                else None
            ),
        }

    def get_answer_key(self, obj: CourseMaster) -> dict | None:
        material = self._get_material(obj)
        if not material or not material.answer_key_file:
            return None
        return {
            'filename': material.answer_key_original_filename or material.answer_key_file.name.split('/')[-1],
            'file_size_bytes': int(material.answer_key_size_bytes or 0),
            'uploaded_at': material.answer_key_uploaded_at,
            'uploaded_by_username': (
                material.answer_key_uploaded_by.username
                if material.answer_key_uploaded_by
                else None
            ),
        }

    def get_assigned_scripts_count(self, obj: CourseMaster) -> int | None:
        return getattr(obj, 'assigned_scripts_count', None)

    def get_packet_numbers(self, obj: CourseMaster) -> list[str] | None:
        return getattr(obj, 'assigned_packet_numbers', None)

    def get_material_updated_at(self, obj: CourseMaster):
        material = self._get_material(obj)
        return material.updated_at if material else None
