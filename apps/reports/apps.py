from django.apps import AppConfig


class ReportsConfig(AppConfig):
    """Configuration for dashboards, progress reports, and mark sheet exports."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.reports'
    label = 'reports'
