"""Development Django settings for dvs_server."""
import os

from .base import *  # noqa: F401, F403
from .base import build_database_config

DEBUG = True

if not SECRET_KEY:
    SECRET_KEY = 'django-insecure-dvs-local-development-only-key'

DATABASES = {
    'default': build_database_config(allow_sqlite_fallback=True),
}

# Allow browser-accessible static/media previews in local dev
X_FRAME_OPTIONS = 'SAMEORIGIN'

if os.getenv('CORS_ALLOW_ALL_DEV', 'False').strip().lower() in ('true', '1', 'yes'):
    CORS_ALLOW_ALL_ORIGINS = True
