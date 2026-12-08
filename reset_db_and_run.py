#!/usr/bin/env python
"""Reset the local PostgreSQL DVS database, migrate, seed, verify, and run Django.

Intended strictly for local development workflows. Enforces multiple
production-safety checks and interactive confirmation before dropping the
configured PostgreSQL database. Existing uploaded files under ``media/`` are
never modified or deleted.

Usage (from ``dvs_server/`` or repository root):
    python dvs_server/reset_db_and_run.py
    python dvs_server/reset_db_and_run.py --yes
    python dvs_server/reset_db_and_run.py --yes --no-server
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

SERVER_DIR = Path(__file__).resolve().parent
ENV_FILE = SERVER_DIR / '.env'
MANAGE_PY = SERVER_DIR / 'manage.py'
MEDIA_DIR = SERVER_DIR / 'media'

ALLOWED_SETTINGS_MODULE = 'config.settings.dev'
ALLOWED_DB_ENGINE = 'django.db.backends.postgresql'
LOCAL_DB_HOSTS = {'127.0.0.1', 'localhost', '::1'}
SYSTEM_DB_NAMES = {'postgres', 'template0', 'template1'}
PROD_ENV_VALUES = {'prod', 'production', 'staging', 'stage', 'live'}
PROD_ENV_KEYS = ('ENV', 'ENVIRONMENT', 'APP_ENV', 'DJANGO_ENV', 'FLASK_ENV', 'NODE_ENV')
CLOUD_MARKER_KEYS = (
    'RENDER',
    'RAILWAY_ENVIRONMENT',
    'FLY_APP_NAME',
    'DYNO',
    'HEROKU_APP_NAME',
    'KUBERNETES_SERVICE_HOST',
    'VERCEL',
    'AWS_EXECUTION_ENV',
)
PROD_NAME_PATTERN = re.compile(
    r'(?:^|[_\-.])(prod|production|live|staging|stage)(?:$|[_\-.])',
    re.IGNORECASE,
)
DEFAULT_SERVER_ADDRPORT = '127.0.0.1:8000'


class SafetyCheckError(RuntimeError):
    """Raised when environment checks fail to prevent unsafe database resets."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line flags for reset_db_and_run.py."""
    parser = argparse.ArgumentParser(
        description=(
            'Reset the local PostgreSQL DVS database, run migrations, seed initial '
            'accounts, run Django checks, and launch the development server.'
        ),
    )
    parser.add_argument(
        '-y',
        '--yes',
        action='store_true',
        help='Skip interactive confirmation before dropping the local database.',
    )
    parser.add_argument(
        '--no-server',
        action='store_true',
        help='Stop after database reset, migrations, seeding, and checks.',
    )
    return parser.parse_args(argv)


def get_env_bool(name: str, default: bool = False) -> bool:
    """Parse a boolean environment variable consistently with Django settings."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('true', '1', 'yes', 'on')


def load_env_file(env_path: Path = ENV_FILE) -> None:
    """Load environment variables from dvs_server/.env."""
    if not env_path.is_file():
        raise SafetyCheckError(
            f"Environment file not found at '{env_path}'. "
            "Copy '.env.example' to '.env' and configure your local PostgreSQL credentials first."
        )
    load_dotenv(env_path, override=False)


def _version_sort_key(path: Path) -> tuple[int, ...]:
    """Extract numeric version segments from a PostgreSQL installation path for sorting."""
    parts = re.findall(r'\d+', path.parent.name)
    return tuple(int(p) for p in parts) if parts else (0,)


def _iter_windows_pg_bin_candidates() -> list[Path]:
    """Discover PostgreSQL bin directories on Windows without hardcoding paths."""
    candidates: list[Path] = []

    custom_bin = os.getenv('PG_BIN_DIR', '').strip()
    if custom_bin:
        candidates.append(Path(custom_bin))

    for exe_name in ('psql', 'pg_isready', 'pg_ctl', 'libpq.dll'):
        found = shutil.which(exe_name)
        if found:
            candidates.append(Path(found).resolve().parent)

    try:
        import winreg

        registry_paths = (
            (r'SOFTWARE\PostgreSQL\Installations', 'Base Directory'),
            (r'SOFTWARE\PostgreSQL Global Development Group\PostgreSQL', 'Location'),
        )
        access_flags = [winreg.KEY_READ]
        if hasattr(winreg, 'KEY_WOW64_64KEY'):
            access_flags.append(winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        if hasattr(winreg, 'KEY_WOW64_32KEY'):
            access_flags.append(winreg.KEY_READ | winreg.KEY_WOW64_32KEY)

        for reg_path, value_name in registry_paths:
            for flags in access_flags:
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path, 0, flags) as key:
                        if value_name == 'Location':
                            base_dir, _ = winreg.QueryValueEx(key, value_name)
                            if base_dir:
                                candidates.append(Path(base_dir) / 'bin')
                        else:
                            subkey_count, _, _ = winreg.QueryInfoKey(key)
                            for idx in range(subkey_count):
                                subkey_name = winreg.EnumKey(key, idx)
                                with winreg.OpenKey(key, subkey_name, 0, flags) as subkey:
                                    try:
                                        base_dir, _ = winreg.QueryValueEx(subkey, value_name)
                                        if base_dir:
                                            candidates.append(Path(base_dir) / 'bin')
                                    except OSError:
                                        continue
                except OSError:
                    continue
    except ImportError:
        pass

    program_dirs = [
        os.environ.get('ProgramFiles', '').strip(),
        os.environ.get('ProgramFiles(x86)', '').strip(),
    ]
    discovered_program_bins: list[Path] = []
    for base in program_dirs:
        if not base:
            continue
        pg_root = Path(base) / 'PostgreSQL'
        if pg_root.is_dir():
            discovered_program_bins.extend(pg_root.glob('*/bin'))
    discovered_program_bins.sort(key=_version_sort_key, reverse=True)
    candidates.extend(discovered_program_bins)

    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        norm = os.path.normcase(os.path.normpath(str(candidate)))
        if norm not in seen:
            seen.add(norm)
            unique.append(candidate)
    return unique


def configure_windows_libpq() -> Path | None:
    """Ensure libpq.dll is discoverable on Windows for psycopg pure-python/ctypes mode."""
    if os.name != 'nt':
        return None

    current_path = os.environ.get('PATH', '')
    normalized_path_entries = {
        os.path.normcase(os.path.normpath(entry))
        for entry in current_path.split(os.pathsep)
        if entry
    }

    for bin_dir in _iter_windows_pg_bin_candidates():
        if (bin_dir / 'libpq.dll').is_file():
            bin_str = str(bin_dir)
            norm_bin = os.path.normcase(os.path.normpath(bin_str))
            if norm_bin not in normalized_path_entries:
                os.environ['PATH'] = bin_str + os.pathsep + current_path if current_path else bin_str
            if hasattr(os, 'add_dll_directory'):
                os.add_dll_directory(bin_str)
            return bin_dir
    return None


def validate_safety_and_read_config() -> dict[str, Any]:
    """Verify development-only guards and return PostgreSQL connection settings from .env."""
    for marker in CLOUD_MARKER_KEYS:
        if os.getenv(marker, '').strip():
            raise SafetyCheckError(
                f"Refusing to reset database: cloud/production environment variable '{marker}' is set."
            )

    for env_key in PROD_ENV_KEYS:
        val = os.getenv(env_key, '').strip().lower()
        if val in PROD_ENV_VALUES:
            raise SafetyCheckError(
                f"Refusing to reset database: {env_key}='{val}' indicates a non-development environment."
            )

    settings_module = os.getenv('DJANGO_SETTINGS_MODULE', '').strip() or ALLOWED_SETTINGS_MODULE
    if settings_module != ALLOWED_SETTINGS_MODULE:
        raise SafetyCheckError(
            f"Refusing to reset database: DJANGO_SETTINGS_MODULE is '{settings_module}' "
            f"(expected '{ALLOWED_SETTINGS_MODULE}')."
        )

    if not get_env_bool('DEBUG', default=False):
        raise SafetyCheckError(
            "Refusing to reset database: DEBUG must be enabled ('True') in .env."
        )

    db_engine = os.getenv('DB_ENGINE', '').strip()
    if db_engine != ALLOWED_DB_ENGINE:
        raise SafetyCheckError(
            f"Expected DB_ENGINE='{ALLOWED_DB_ENGINE}' in .env, got '{db_engine or '(empty)'}'."
        )

    db_name = os.getenv('DB_NAME', '').strip()
    if not db_name:
        raise SafetyCheckError('DB_NAME is missing or empty in .env.')
    if db_name.lower() in SYSTEM_DB_NAMES:
        raise SafetyCheckError(f"Refusing to reset PostgreSQL system database '{db_name}'.")
    if 'production' in db_name.lower() or PROD_NAME_PATTERN.search(db_name):
        raise SafetyCheckError(
            f"Refusing to reset database '{db_name}': name appears to target a production/staging database."
        )

    db_host = os.getenv('DB_HOST', '').strip()
    if db_host.lower() not in LOCAL_DB_HOSTS:
        raise SafetyCheckError(
            f"Refusing to reset database on non-local host '{db_host or '(empty)'}'. "
            f"Only local hosts ({', '.join(sorted(LOCAL_DB_HOSTS))}) are permitted."
        )

    db_user = os.getenv('DB_USER', '').strip()
    if not db_user:
        raise SafetyCheckError('DB_USER is missing or empty in .env.')

    raw_port = os.getenv('DB_PORT', '5432').strip()
    try:
        db_port = int(raw_port)
        if not (1 <= db_port <= 65535):
            raise ValueError('Port out of range')
    except ValueError as exc:
        raise SafetyCheckError(f"Invalid DB_PORT value '{raw_port}' in .env.") from exc

    server_addrport = (
        os.getenv('DEV_SERVER_ADDRPORT', DEFAULT_SERVER_ADDRPORT).strip()
        or DEFAULT_SERVER_ADDRPORT
    )

    return {
        'settings_module': settings_module,
        'db_engine': db_engine,
        'db_name': db_name,
        'db_user': db_user,
        'db_password': os.getenv('DB_PASSWORD', ''),
        'db_host': db_host,
        'db_port': db_port,
        'maintenance_db': os.getenv('PG_MAINTENANCE_DB', 'postgres').strip() or 'postgres',
        'server_addrport': server_addrport,
    }


def _parse_addrport(addrport: str) -> tuple[str, int] | None:
    """Extract (host, port) from a Django runserver addrport string."""
    if ':' not in addrport:
        if addrport.isdigit():
            return ('127.0.0.1', int(addrport))
        return None
    host, _, raw_port = addrport.rpartition(':')
    host = host.strip('[]') or '127.0.0.1'
    if raw_port.isdigit():
        return (host, int(raw_port))
    return None


def check_server_port_available(addrport: str) -> None:
    """Fail early before resetting the DB if the target dev server port is already occupied."""
    parsed = _parse_addrport(addrport)
    if parsed is None:
        return
    host, port = parsed
    probe_host = '127.0.0.1' if host in ('0.0.0.0', '') else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.5):
            pass
    except OSError:
        return
    raise SafetyCheckError(
        f"Cannot start development server: {probe_host}:{port} is already in use. "
        "Stop the existing server (Ctrl+C) or run with '--no-server'."
    )


def confirm_database_reset(config: dict[str, Any], *, auto_yes: bool) -> None:
    """Display target database details and require explicit confirmation before dropping."""
    print('=== DVS Local PostgreSQL Reset & Run ===')
    print(f"Settings module : {config['settings_module']}")
    print(f"Target database : {config['db_host']}:{config['db_port']}/{config['db_name']}")
    print(f"Database user   : {config['db_user']}")
    print('Media files     : preserved (uploaded PDFs in media/ will not be touched)')
    print()

    if auto_yes:
        print('[--yes] Skipping interactive confirmation prompt.')
        return

    if not sys.stdin or not sys.stdin.isatty():
        raise SafetyCheckError(
            'Interactive confirmation required before dropping the database. '
            'Run interactively or pass --yes.'
        )

    prompt = (
        f"WARNING: All tables and data in local database '{config['db_name']}' will be "
        f"permanently deleted.\nType 'yes' or '{config['db_name']}' to continue: "
    )
    response = input(prompt).strip()
    if response.lower() != 'yes' and response != config['db_name']:
        raise SafetyCheckError('Database reset cancelled by user.')


def reset_postgres_database(config: dict[str, Any]) -> None:
    """Drop the target PostgreSQL database (terminating active connections) and recreate it."""
    try:
        import psycopg
        from psycopg import sql
    except ImportError as exc:
        raise RuntimeError(
            'Failed to import psycopg. Ensure project requirements are installed and '
            'PostgreSQL client libraries (libpq.dll on Windows) are available.'
        ) from exc

    db_name = config['db_name']
    conn_kwargs = {
        'dbname': config['maintenance_db'],
        'user': config['db_user'],
        'password': config['db_password'],
        'host': config['db_host'],
        'port': config['db_port'],
        'autocommit': True,
        'connect_timeout': 5,
    }

    try:
        with psycopg.connect(**conn_kwargs) as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT 1 FROM pg_database WHERE datname = %s;', (db_name,))
                exists = cur.fetchone() is not None

                if exists:
                    cur.execute(
                        """
                        SELECT pg_terminate_backend(pid)
                        FROM pg_stat_activity
                        WHERE datname = %s AND pid <> pg_backend_pid();
                        """,
                        (db_name,),
                    )
                    terminated = len(cur.fetchall())
                    if terminated:
                        print(f"  Terminated {terminated} active connection(s) to '{db_name}'.")

                    cur.execute(sql.SQL('DROP DATABASE IF EXISTS {}').format(sql.Identifier(db_name)))
                    print(f"  Dropped existing database '{db_name}'.")
                else:
                    print(f"  Database '{db_name}' did not exist; creating fresh database.")

                cur.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(db_name)))
                print(f"  Created database '{db_name}'.")
    except psycopg.Error as exc:
        raise RuntimeError(
            f"PostgreSQL operation failed while resetting '{db_name}' on "
            f"{config['db_host']}:{config['db_port']}: {exc}\n"
            'Verify that PostgreSQL is running locally and that DB_USER/DB_PASSWORD in .env '
            'have CREATEDB / database owner privileges.'
        ) from exc


def ensure_media_directory(media_dir: Path = MEDIA_DIR) -> None:
    """Ensure MEDIA_ROOT exists without touching any existing uploaded files."""
    media_dir.mkdir(parents=True, exist_ok=True)


def run_manage_command(
    args: list[str],
    *,
    env: dict[str, str],
) -> None:
    """Execute a Django manage.py command inside dvs_server/."""
    if not MANAGE_PY.is_file():
        raise RuntimeError(f"Could not find manage.py at '{MANAGE_PY}'.")

    sys.stdout.flush()
    sys.stderr.flush()
    cmd = [sys.executable, str(MANAGE_PY), *args]
    subprocess.run(cmd, cwd=str(SERVER_DIR), env=env, check=True)


def main(argv: list[str] | None = None) -> int:
    """Run the complete local PostgreSQL reset, migration, seeding, check, and server startup."""
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)

    args = parse_args(argv)

    try:
        load_env_file(ENV_FILE)
        config = validate_safety_and_read_config()
        if not args.no_server:
            check_server_port_available(config['server_addrport'])
        pg_bin = configure_windows_libpq()
        if pg_bin:
            print(f'Detected PostgreSQL client binaries: {pg_bin}')
        confirm_database_reset(config, auto_yes=args.yes)
    except (SafetyCheckError, KeyboardInterrupt, EOFError) as exc:
        print(f'\nAborted: {exc}', file=sys.stderr)
        return 1

    child_env = os.environ.copy()
    child_env['DJANGO_SETTINGS_MODULE'] = config['settings_module']

    total_steps = 4 if args.no_server else 5

    try:
        print(f"\n[1/{total_steps}] Resetting PostgreSQL database '{config['db_name']}'...")
        reset_postgres_database(config)

        print(f'\n[2/{total_steps}] Applying Django migrations...')
        run_manage_command(['migrate', '--noinput'], env=child_env)

        print(f'\n[3/{total_steps}] Seeding initial Admin and Examiner accounts...')
        run_manage_command(['seed_users'], env=child_env)

        print(f'\n[4/{total_steps}] Verifying database checks and media storage...')
        ensure_media_directory(MEDIA_DIR)
        run_manage_command(['migrate', '--check'], env=child_env)
        run_manage_command(['check', '--database', 'default'], env=child_env)

        print('\nDatabase initialization complete.')
        print(f"  Database : {config['db_name']} ({config['db_host']}:{config['db_port']})")
        print('  Seeded   : admin / examiner (via seed_users)')

        if args.no_server:
            print('  Server   : skipped (--no-server)')
            return 0

        addrport = config['server_addrport']
        print(f'\n[5/{total_steps}] Starting Django development server at http://{addrport}/ ...')
        run_manage_command(['runserver', addrport], env=child_env)
        return 0
    except KeyboardInterrupt:
        print('\nDevelopment server stopped.')
        return 0
    except subprocess.CalledProcessError as exc:
        print(
            f'\nCommand failed with exit code {exc.returncode}: {" ".join(exc.cmd)}',
            file=sys.stderr,
        )
        return exc.returncode or 1
    except Exception as exc:
        print(f'\nError: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
