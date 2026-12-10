"""Fail closed before a production migration starts with example settings."""
import os
import re
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def validate_service_url(database, name, value):
    try:
        service = make_url(value)
    except (ValueError, ArgumentError):
        raise SystemExit(f'Set a valid {name}.') from None
    if (service.drivername != database.drivername or service.host != database.host
            or service.port != database.port or service.database != database.database or service.query
            or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', service.username or '')
            or service.username in {database.username, 'postgres', 'public', 'none', 'current_user', 'session_user'}
            or service.username.startswith('pg_') or not service.password or len(service.password) < 24
            or service.password == database.password
            or any(marker in service.password.upper() for marker in ('REPLACE', 'CHANGEME'))):
        raise SystemExit(f'{name} must use a distinct login and strong password for the same PostgreSQL database.')
    return service


def validate_database_roles(database):
    migration = validate_service_url(database, 'MIGRATION_DATABASE_URL', os.environ.get('MIGRATION_DATABASE_URL', ''))
    runtime = validate_service_url(database, 'RUNTIME_DATABASE_URL', os.environ.get('RUNTIME_DATABASE_URL', ''))
    if migration.username == runtime.username or migration.password == runtime.password:
        raise SystemExit('The migration and runtime logins must have different usernames and passwords.')
    return migration, runtime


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

    admin_domain = os.environ.get('ADMIN_DOMAIN', '').strip().lower()
    expected_origins = f'https://{domain}'
    if admin_domain:
        admin_parsed = urlsplit(f'https://{admin_domain}')
        if (admin_parsed.netloc != admin_domain or not admin_parsed.hostname or
                admin_parsed.username or admin_parsed.password or
                admin_parsed.path or admin_parsed.query or admin_parsed.fragment or
                admin_domain == domain or
                admin_domain.endswith('.example.com') or admin_domain == 'example.com' or
                admin_parsed.hostname in {'localhost', '127.0.0.1'}):
            raise SystemExit('Set ADMIN_DOMAIN to a distinct public DNS name or leave it empty.')
        expected_origins = f'{expected_origins},https://{admin_domain}'

    vendor_domain = os.environ.get('VENDOR_DOMAIN', '').strip().lower()
    if vendor_domain:
        vendor_parsed = urlsplit(f'https://{vendor_domain}')
        if (vendor_parsed.netloc != vendor_domain or not vendor_parsed.hostname or
                vendor_parsed.username or vendor_parsed.password or
                vendor_parsed.path or vendor_parsed.query or vendor_parsed.fragment or
                vendor_domain in {domain, admin_domain} or
                vendor_domain.endswith('.example.com') or vendor_domain == 'example.com' or
                vendor_parsed.hostname in {'localhost', '127.0.0.1'}):
            raise SystemExit('Set VENDOR_DOMAIN to a distinct public DNS name or leave it empty.')
        expected_origins = f'{expected_origins},https://{vendor_domain}'

    if os.environ.get('ALLOWED_ORIGINS') != expected_origins:
        raise SystemExit('ALLOWED_ORIGINS must match the exact HTTPS site (and optional admin/vendor) origins.')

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

    validate_database_roles(database)

    print('Production deployment configuration passed preflight.')


if __name__ == '__main__':
    main()
