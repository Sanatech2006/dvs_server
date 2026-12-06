"""Idempotent management command to seed the initial Admin and Examiner test accounts."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

User = get_user_model()


SEED_ACCOUNTS = (
    {
        'username': 'admin',
        'password': 'jmc',
        'role': User.Role.ADMIN,
        'email': 'admin@dvs.local',
        'first_name': 'System',
        'last_name': 'Administrator',
        'is_staff': True,
        'is_superuser': True,
    },
    {
        'username': 'examiner',
        'password': 'jmc',
        'role': User.Role.EXAMINER,
        'email': 'examiner@dvs.local',
        'first_name': 'Test',
        'last_name': 'Examiner',
        'is_staff': False,
        'is_superuser': False,
    },
)


class Command(BaseCommand):
    """Create or ensure the two initial testing user accounts idempotently."""

    help = 'Seed exactly two initial testing accounts (admin and examiner) idempotently.'

    @transaction.atomic
    def handle(self, *args, **options):
        created_count = 0
        updated_count = 0

        for spec in SEED_ACCOUNTS:
            user, created = User.objects.get_or_create(
                username=spec['username'],
                defaults={
                    'email': spec['email'],
                    'first_name': spec['first_name'],
                    'last_name': spec['last_name'],
                    'role': spec['role'],
                    'is_staff': spec['is_staff'],
                    'is_superuser': spec['is_superuser'],
                    'is_active': True,
                },
            )
            user.role = spec['role']
            user.is_staff = spec['is_staff']
            user.is_superuser = spec['is_superuser']
            user.is_active = True
            if not user.email:
                user.email = spec['email']
            if not user.first_name:
                user.first_name = spec['first_name']
            if not user.last_name:
                user.last_name = spec['last_name']
            user.set_password(spec['password'])
            user.save()

            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f"Created {spec['role']} user '{spec['username']}'."))
            else:
                updated_count += 1
                self.stdout.write(self.style.NOTICE(f"Verified/updated {spec['role']} user '{spec['username']}'."))

        self.stdout.write(
            self.style.SUCCESS(
                f'Seed complete: {created_count} created, {updated_count} verified/updated.'
            )
        )
