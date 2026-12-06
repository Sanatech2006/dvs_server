"""Serializers for CourseMaster, Examination, and StudentMaster."""
from rest_framework import serializers

from .models import CourseMaster, Examination, StudentMaster
from .services import (
    save_course_record,
    save_student_record,
    validate_course_payload,
    validate_student_payload,
)


class CourseMasterSerializer(serializers.ModelSerializer):
    """Serializer for CourseMaster with unified backend validation."""

    packets_count = serializers.SerializerMethodField()

    class Meta:
        model = CourseMaster
        fields = [
            'id',
            'course_code',
            'course_title',
            'department_code',
            'year',
            'semester',
            'packets_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'packets_count', 'created_at', 'updated_at']

    def get_packets_count(self, obj: CourseMaster) -> int:
        if hasattr(obj, 'annotated_packets_count'):
            return obj.annotated_packets_count
        return obj.packets.count()

    def validate(self, attrs):
        merged = {
            'course_code': attrs.get('course_code', self.instance.course_code if self.instance else ''),
            'course_title': attrs.get('course_title', self.instance.course_title if self.instance else ''),
            'department_code': attrs.get('department_code', self.instance.department_code if self.instance else ''),
            'year': attrs.get('year', self.instance.year if self.instance else ''),
            'semester': attrs.get('semester', self.instance.semester if self.instance else ''),
        }
        cleaned, errors = validate_course_payload(merged, instance=self.instance)
        if errors:
            raise serializers.ValidationError(errors)
        return cleaned

    def create(self, validated_data):
        return save_course_record(validated_data)

    def update(self, instance, validated_data):
        return save_course_record(validated_data, instance=instance)


class ExaminationSerializer(serializers.ModelSerializer):
    """Serializer for Examination session windows."""

    class Meta:
        model = Examination
        fields = [
            'id',
            'examination_name',
            'start_date',
            'end_date',
            'status',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate(self, attrs):
        start_date = attrs.get('start_date', self.instance.start_date if self.instance else None)
        end_date = attrs.get('end_date', self.instance.end_date if self.instance else None)
        if start_date and end_date and end_date < start_date:
            raise serializers.ValidationError({'end_date': 'End date must be on or after start date.'})
        return attrs


class StudentMasterSerializer(serializers.ModelSerializer):
    """Serializer for StudentMaster with unified foreign-key & duplicate validation."""

    packet_number = serializers.CharField(write_only=False, source='packet_id', required=True)
    course_title = serializers.CharField(source='packet.course.course_title', read_only=True)
    department_code = serializers.CharField(source='packet.course.department_code', read_only=True)
    has_uploaded_script = serializers.SerializerMethodField()

    class Meta:
        model = StudentMaster
        fields = [
            'id',
            'register_number',
            'course_code',
            'packet_number',
            'course_title',
            'department_code',
            'has_uploaded_script',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'course_title',
            'department_code',
            'has_uploaded_script',
            'created_at',
            'updated_at',
        ]

    def get_has_uploaded_script(self, obj: StudentMaster) -> bool:
        if hasattr(obj, 'uploaded_scripts_count'):
            return obj.uploaded_scripts_count > 0
        return obj.answer_scripts.exists()

    def validate(self, attrs):
        packet_number_val = attrs.get(
            'packet_id',
            self.instance.packet_id if self.instance else '',
        )
        merged = {
            'register_number': attrs.get('register_number', self.instance.register_number if self.instance else ''),
            'course_code': attrs.get('course_code', self.instance.course_code if self.instance else ''),
            'packet_number': packet_number_val,
        }
        cleaned, errors = validate_student_payload(merged, instance=self.instance)
        if errors:
            raise serializers.ValidationError(errors)
        return cleaned

    def create(self, validated_data):
        return save_student_record(validated_data)

    def update(self, instance, validated_data):
        return save_student_record(validated_data, instance=instance)
