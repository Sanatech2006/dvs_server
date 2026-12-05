"""Tests for account, staff management, and staff master models."""
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase

from .models import StaffManagement, StaffMaster

User = get_user_model()


class AccountModelsTests(TestCase):
    """Verify user_account, staff_management, and staff_master schema behavior."""

    def test_create_user_and_staff_management(self):
        user = User.objects.create_user(
            username='examiner01',
            password='secure-password-123',
            email='examiner01@example.edu',
            role=User.Role.EXAMINER,
        )
        self.assertEqual(user.role, User.Role.EXAMINER)

        profile = StaffManagement.objects.create(
            user=user,
            staff_id='STF-1001',
            staff_name='Dr. A. Kumar',
            department='CSE',
            designation='Associate Professor',
            phone_number='9876543210',
        )
        self.assertEqual(profile.user_id, user.id)
        self.assertEqual(user.staff_profile, profile)

    def test_staff_management_one_to_one_enforced(self):
        user = User.objects.create_user(username='admin01', password='pw', role=User.Role.ADMIN)
        StaffManagement.objects.create(user=user, staff_id='STF-1', staff_name='Alice')
        with self.assertRaises(IntegrityError):
            StaffManagement.objects.create(user=user, staff_id='STF-2', staff_name='Alice Dup')

    def test_staff_master_unique_staff_id(self):
        StaffMaster.objects.create(
            staff_id='STF-2001',
            staff_name='Prof. B. Rao',
            department_code='ECE',
            password='hashed-or-initial-password',
        )
        with self.assertRaises(IntegrityError):
            StaffMaster.objects.create(
                staff_id='STF-2001',
                staff_name='Duplicate',
                department_code='ECE',
                password='pw',
            )
