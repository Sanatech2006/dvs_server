from django.apps import AppConfig


class AcademicsConfig(AppConfig):
    """Configuration for academic master data (students, examinations, courses)."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.academics'
    label = 'academics'
