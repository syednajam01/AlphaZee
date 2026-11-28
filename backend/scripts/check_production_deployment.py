"""Fail closed before a production migration starts with example settings."""
import os
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def validate_runtime_url(database, runtime_url):
    try:
        runtime = make_url(runtime_url)
    except (ValueError, ArgumentError):
        raise SystemExit('Use a valid RUNTIME_DATABASE_URL for the API role.') from None
    if (runtime.drivername != database.drivername or runtime.host != database.host
            or runtime.port != database.port or runtime.database != database.database or runtime.query
            or not runtime.username or runtime.username in {database.username, 'postgres', 'public'}
            or runtime.username.startswith('pg_') or not runtime.password or len(runtime.password) < 24
            or runtime.password == database.password
            or any(marker in runtime.password.upper() for marker in ('REPLACE', 'CHANGEME'))):
        raise SystemExit('The API runtime role must use separate strong credentials for the same PostgreSQL database.')
    return runtime


def main() -> None:
    if os.environ.get('APP_ENV') != 'production':
        raise SystemExit('Production deployment requires APP_ENV=production.')
    if os.environ.get('DEBUG', '').lower() != 'false':
        raise SystemExit('Production deployment requires DEBUG=false.')
    if os.environ.get('TEST_CHECKOUT_ENABLED', '').lower() != 'false':
        raise SystemExit('Production deployment requires TEST_CHECKOUT_ENABLED=false.')
    release = os.environ.get('PRODUCTION_CHECKOUT_ENABLED', 'false').lower()
    if release not in {'true', 'false'}:
        raise SystemExit('PRODUCTION_CHECKOUT_ENABLED must be true or false.')
    if os.environ.get('CHECKOUT_LAB', 'false').lower() != 'false':
        raise SystemExit('Production cannot run the checkout lab.')

    domain = os.environ.get('SITE_DOMAIN', '').strip().lower()
    parsed = urlsplit(f'https://{domain}')
    if (not domain or parsed.netloc != domain or not parsed.hostname or
            parsed.username or parsed.password or
            parsed.path or parsed.query or parsed.fragment or
            domain.endswith('.example.com') or domain == 'example.com' or
            parsed.hostname in {'localhost', '127.0.0.1'}):
        raise SystemExit('Set SITE_DOMAIN to the real public DNS name.')
    if os.environ.get('ALLOWED_ORIGINS') != f'https://{domain}':
        raise SystemExit('ALLOWED_ORIGINS must be the exact HTTPS site origin.')

    try:
        database = make_url(os.environ['DATABASE_URL'])
    except (KeyError, ValueError, ArgumentError) as error:
        raise SystemExit('Set a valid production DATABASE_URL.') from error
    if (database.get_backend_name() != 'postgresql' or database.host != 'db' or
            database.port != 5432 or not database.database or not database.username or
            not database.password or len(database.password) < 20 or
            'REPLACE' in database.password.upper() or 'CHANGEME' in database.password.upper()):
        raise SystemExit('Use a strong production PostgreSQL URL pointing to db:5432.')
    if database.query or (database.database or '').endswith('_test'):
        raise SystemExit('Production requires a non-test database without connection query overrides.')
    if (database.username != os.environ.get('POSTGRES_USER') or
            database.database != os.environ.get('POSTGRES_DB') or
            database.password != os.environ.get('POSTGRES_PASSWORD')):
        raise SystemExit('DATABASE_URL credentials must match the PostgreSQL service configuration.')

    if runtime_url := os.environ.get('RUNTIME_DATABASE_URL'):
        validate_runtime_url(database, runtime_url)

    print('Production deployment configuration passed preflight.')


if __name__ == '__main__':
    main()
