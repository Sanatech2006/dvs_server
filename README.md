# DVS Server

Backend API service for the **Digital Valuation System (DVS)**, built with **Django** and **Django REST Framework** using JWT authentication.

## Project Structure

```text
dvs_server/
├── manage.py
├── reset_db_and_run.py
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

## Setup (New Windows System)

1. Ensure **Python 3.11+** and **PostgreSQL** are installed, and the PostgreSQL service is running locally.
2. Create and activate a virtual environment inside `dvs_server/`, then install dependencies:
   ```powershell
   cd dvs_server
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` and update your local configuration:
   ```powershell
   Copy-Item .env.example .env
   ```
   Set your PostgreSQL values in `.env`:
   - `DJANGO_SETTINGS_MODULE=config.settings.dev`
   - `DEBUG=True`
   - `DB_ENGINE=django.db.backends.postgresql`
   - `DB_NAME=dvs` (or `dvs_db`)
   - `DB_USER=postgres`
   - `DB_PASSWORD=<your-local-postgres-password>`
   - `DB_HOST=127.0.0.1`
   - `DB_PORT=5432`
   - *(Windows note)* If Windows Application Control blocks `psycopg_binary`, add `PSYCOPG_IMPL=python` to `.env`. `reset_db_and_run.py` automatically locates `libpq.dll` via `PATH`, the Windows Registry, or `%ProgramFiles%\PostgreSQL\*\bin` (or set `PG_BIN_DIR` in `.env` if installed elsewhere).
   - *(Optional SQLite mode)* Leave `DB_ENGINE` blank during local development to use SQLite instead of PostgreSQL.

## Quick Start: Reset PostgreSQL Database & Run Server

For local PostgreSQL development, run a single command from `dvs_server/` (with your virtual environment activated):

```powershell
python reset_db_and_run.py
```

Or from the repository root:

```powershell
python dvs_server/reset_db_and_run.py
```

### What `reset_db_and_run.py` Does

1. Validates development-only safety checks (`config.settings.dev`, `DEBUG=True`, PostgreSQL backend, localhost `DB_HOST`, non-production `DB_NAME`, and no production/cloud env markers) and asks for confirmation before deleting data.
2. Connects to the local PostgreSQL maintenance database (`postgres`), terminates active sessions on the target database, drops it if it exists, and recreates it cleanly.
3. Runs `python manage.py migrate --noinput`.
4. Runs `python manage.py seed_users` to create the initial testing accounts:
   - **Admin**: username `admin`, password `jmc`
   - **Examiner**: username `examiner`, password `jmc`
5. Ensures `media/` exists (preserving all existing uploaded PDF files) and runs `migrate --check` and `check --database default`.
6. Starts the Django development server at `http://127.0.0.1:8000/`.

### Optional Flags

- `--yes` / `-y`: Skip the interactive confirmation prompt before dropping the database.
- `--no-server`: Perform the database reset, migrations, seeding, and checks without starting `runserver`.

Examples:

```powershell
python reset_db_and_run.py --yes
python reset_db_and_run.py --yes --no-server
```

## Manual Checks and Tests

```powershell
python manage.py check
python manage.py test
```

## Base API Endpoints

- `GET /api/v1/health/` – Public service liveness check
- `POST /api/v1/auth/token/` – Obtain JWT access & refresh tokens
- `POST /api/v1/auth/token/refresh/` – Refresh JWT access token
- `POST /api/v1/auth/token/verify/` – Verify JWT token
