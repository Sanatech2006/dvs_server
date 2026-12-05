from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Configuration for authentication, roles, and staff/user accounts."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.accounts'
    label = 'accounts'
