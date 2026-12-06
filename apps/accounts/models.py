"""Account, role, and staff models for the DVS database structure."""
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models

from apps.core.models import TimeStampedModel


class User(AbstractUser):
    """Custom user account model with role-based access control."""

    class Role(models.TextChoices):
        ADMIN = 'ADMIN', 'Admin'
        EXAMINER = 'EXAMINER', 'Examiner'

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.EXAMINER,
        db_index=True,
    )

    class Meta:
        db_table = 'user_account'

    def __str__(self) -> str:
        return f'{self.username} ({self.role})'


class StaffManagement(TimeStampedModel):
    """Extended staff profile linked one-to-one with a user account."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='staff_profile',
    )
    staff_id = models.CharField(max_length=50, unique=True)
    staff_name = models.CharField(max_length=255)
    department = models.CharField(max_length=100, blank=True, default='')
    designation = models.CharField(max_length=100, blank=True, default='')
    phone_number = models.CharField(max_length=20, blank=True, default='')

    class Meta:
        db_table = 'staff_management'

    def __str__(self) -> str:
        return f'{self.staff_id} - {self.staff_name}'


class StaffMaster(TimeStampedModel):
    """Master table for pre-registered staff / examiner records."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='staff_master',
    )
    staff_id = models.CharField(max_length=50, unique=True)
    staff_name = models.CharField(max_length=255)
    department_code = models.CharField(max_length=50, db_index=True)
    password = models.CharField(max_length=128)

    class Meta:
        db_table = 'staff_master'
        ordering = ['staff_id']

    def __str__(self) -> str:
        return f'{self.staff_id} - {self.staff_name}'
