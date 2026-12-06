"""Serializers for authentication and StaffMaster management."""
from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import StaffMaster
from .services import save_staff_record, validate_staff_payload

User = get_user_model()


def serialize_user_profile(user: User) -> dict:
    """Build a consistent user profile dictionary including linked StaffMaster details."""
    staff_profile = getattr(user, 'staff_master', None)
    return {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'first_name': user.first_name,
        'last_name': user.last_name,
        'role': 'ADMIN' if user.is_superuser else user.role,
        'is_superuser': user.is_superuser,
        'staff_id': staff_profile.staff_id if staff_profile else None,
        'staff_name': staff_profile.staff_name if staff_profile else None,
        'department_code': staff_profile.department_code if staff_profile else None,
    }


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    """JWT token serializer returning tokens along with user role and profile info."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['username'] = user.username
        token['role'] = 'ADMIN' if user.is_superuser else user.role
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        data['user'] = serialize_user_profile(self.user)
        return data


class StaffMasterSerializer(serializers.ModelSerializer):
    """Serializer for StaffMaster records using shared backend validation."""

    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        style={'input_type': 'password'},
    )
    has_login_account = serializers.SerializerMethodField()
    assigned_scripts_count = serializers.SerializerMethodField()

    class Meta:
        model = StaffMaster
        fields = [
            'id',
            'staff_id',
            'staff_name',
            'department_code',
            'password',
            'has_login_account',
            'assigned_scripts_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'has_login_account', 'assigned_scripts_count', 'created_at', 'updated_at']

    def get_has_login_account(self, obj: StaffMaster) -> bool:
        return bool(obj.user_id)

    def get_assigned_scripts_count(self, obj: StaffMaster) -> int:
        if hasattr(obj, 'active_assignments_count'):
            return obj.active_assignments_count
        return obj.script_assignments.filter(is_active=True).count()

    def validate(self, attrs):
        merged = {
            'staff_id': attrs.get('staff_id', self.instance.staff_id if self.instance else ''),
            'staff_name': attrs.get('staff_name', self.instance.staff_name if self.instance else ''),
            'department_code': attrs.get('department_code', self.instance.department_code if self.instance else ''),
            'password': attrs.get('password', ''),
        }
        cleaned, errors = validate_staff_payload(merged, instance=self.instance)
        if errors:
            raise serializers.ValidationError(errors)
        return cleaned

    def create(self, validated_data):
        return save_staff_record(validated_data)

    def update(self, instance, validated_data):
        return save_staff_record(validated_data, instance=instance)
