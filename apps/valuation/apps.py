from django.apps import AppConfig


class ValuationConfig(AppConfig):
    """Configuration for question patterns, script assignments, evaluation, and moderation."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.valuation'
    label = 'valuation'
