# DVS Server

Backend API service for the **Digital Valuation System (DVS)**, built with **Django** and **Django REST Framework** using JWT authentication.

## Project Structure

```text
dvs_server/
├── manage.py
├── requirements.txt
├── requirements/
│   ├── base.txt
│   ├── dev.txt
│   └── prod.txt
├── config/
│   ├── asgi.py
│   ├── wsgi.py
│   ├── urls.py
│   └── settings/
│       ├── base.py
│       ├── dev.py
│       └── prod.py
└── apps/
    ├── core/        # Shared abstract base models, pagination, health check
    ├── accounts/    # Authentication (JWT), role & user/examiner management
    ├── academics/   # Students, examinations, courses
    ├── valuation/   # Question patterns, script assignments, evaluation, moderation
    └── reports/     # Analytics, progress tracking, mark sheets & exports
```

## Setup

1. Create and activate a virtual environment, then install dependencies:
   ```bash
   python -m venv .venv
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and configure your database and secret key.
   - Leave `DB_ENGINE` blank during local development to use SQLite fallback, or configure PostgreSQL.
3. Run checks and tests:
   ```bash
   python manage.py check
   python manage.py test
   ```

## Base API Endpoints

- `GET /api/v1/health/` – Public service liveness check
- `POST /api/v1/auth/token/` – Obtain JWT access & refresh tokens
- `POST /api/v1/auth/token/refresh/` – Refresh JWT access token
- `POST /api/v1/auth/token/verify/` – Verify JWT token
