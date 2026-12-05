"""Account models placeholder for the upcoming DVS database structure."""
from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Minimal custom user model; extend with fields from the finalized schema."""

    class Meta:
        db_table = 'dvs_users'
