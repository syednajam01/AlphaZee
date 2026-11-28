"""Provision separated database roles and migrate with the schema login."""
from contextlib import closing
import os
import subprocess

from psycopg2 import connect, sql
from psycopg2.extensions import encrypt_password
from sqlalchemy.engine import make_url

from app.runtime_database_role import runtime_role_is_restricted
from scripts.check_production_deployment import validate_database_roles

MIGRATION_LOCK = 7814620193982
RELATION_KINDS = {'r': 'TABLE', 'p': 'TABLE', 'S': 'SEQUENCE', 'v': 'VIEW', 'm': 'MATERIALIZED VIEW'}


def ensure_login(cursor, service):
    cursor.execute("""
        SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls,
               EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role.oid)
        FROM pg_roles AS role WHERE rolname = %s
    """, (service.username,))
    existing = cursor.fetchone()
    if existing and any(existing):
        raise RuntimeError('The deployment logins must be dedicated and unprivileged.')
    action = sql.SQL('ALTER ROLE') if existing else sql.SQL('CREATE ROLE')
    verifier = encrypt_password(service.password, service.username, scope=cursor, algorithm='scram-sha-256')
    cursor.execute(sql.SQL('{} {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
                           'NOBYPASSRLS NOINHERIT PASSWORD %s').format(action, sql.Identifier(service.username)),
                   (verifier,))


def adopt_application_objects(cursor, owner, migration):
    # Scope adoption to the dedicated application's public schema. PostgreSQL
    # moves indexes and owned serial/identity sequences along with their table.
    cursor.execute("""
        SELECT relkind, relname
        FROM pg_class AS object JOIN pg_namespace AS schema ON schema.oid = object.relnamespace
        WHERE schema.nspname = 'public' AND object.relowner = (SELECT oid FROM pg_roles WHERE rolname = %s)
          AND relkind IN ('r', 'p', 'S', 'v', 'm')
          AND NOT EXISTS (
              SELECT 1 FROM pg_depend WHERE classid = 'pg_class'::regclass AND objid = object.oid
              AND (deptype = 'e' OR (object.relkind = 'S' AND deptype IN ('a', 'i')))
          )
        ORDER BY relkind, relname
    """, (owner,))
    for kind, name in cursor.fetchall():
        cursor.execute(sql.SQL('ALTER {} {} OWNER TO {}').format(
            sql.SQL(RELATION_KINDS[kind]), sql.Identifier('public', name), migration))

    cursor.execute("""
        SELECT typname FROM pg_type AS object JOIN pg_namespace AS schema ON schema.oid = object.typnamespace
        WHERE schema.nspname = 'public' AND object.typowner = (SELECT oid FROM pg_roles WHERE rolname = %s)
          AND typtype = 'e'
        AND NOT EXISTS (SELECT 1 FROM pg_depend WHERE classid = 'pg_type'::regclass
                        AND objid = object.oid AND deptype = 'e')
        ORDER BY typname
    """, (owner,))
    for name, in cursor.fetchall():
        cursor.execute(sql.SQL('ALTER TYPE {} OWNER TO {}').format(sql.Identifier('public', name), migration))

    cursor.execute("""
        SELECT proname
        FROM pg_proc AS object JOIN pg_namespace AS schema ON schema.oid = object.pronamespace
        WHERE schema.nspname = 'public' AND object.proowner = (SELECT oid FROM pg_roles WHERE rolname = %s)
          AND object.pronargs = 0
          AND proname IN ('guard_checkout_attempt_insert', 'reject_financial_evidence_change')
          AND prorettype = 'trigger'::regtype
    """, (owner,))
    for name, in cursor.fetchall():
        cursor.execute(sql.SQL('ALTER FUNCTION {}() OWNER TO {}').format(sql.Identifier('public', name), migration))


def prepare(cursor, owner, migration, runtime):
    cursor.execute("SET LOCAL lock_timeout = '5s'")
    ensure_login(cursor, migration)
    ensure_login(cursor, runtime)
    migration_role, runtime_role = (sql.Identifier(service.username) for service in (migration, runtime))
    cursor.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
    cursor.execute(sql.SQL('REVOKE CREATE ON SCHEMA public FROM {}').format(runtime_role))
    cursor.execute(sql.SQL('GRANT USAGE, CREATE ON SCHEMA public TO {}').format(migration_role))
    cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(runtime_role))
    for role in (migration_role, runtime_role):
        cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(owner.database), role))
    adopt_application_objects(cursor, owner.username, migration_role)


def grant_runtime_access(cursor, migration, runtime):
    cursor.execute("SET LOCAL lock_timeout = '5s'")
    role = sql.Identifier(runtime.username)
    cursor.execute(sql.SQL('REVOKE ALL ON public.alembic_version FROM PUBLIC, {}').format(role))
    for kind, grant in (('TABLE', 'SELECT, INSERT, UPDATE, DELETE'), ('SEQUENCE', 'USAGE, SELECT')):
        cursor.execute("""
            SELECT object.relname FROM pg_class AS object
            JOIN pg_namespace AS schema ON schema.oid = object.relnamespace
            WHERE schema.nspname = 'public' AND object.relowner = %s::regrole
              AND object.relkind::text = ANY(%s) AND object.relname <> 'alembic_version'
            ORDER BY object.relname
        """, (migration.username, ['r', 'p'] if kind == 'TABLE' else ['S']))
        objects = cursor.fetchall()
        if objects:
            items = sql.SQL(', ').join(sql.Identifier('public', name) for name, in objects)
            cursor.execute(sql.SQL('REVOKE ALL ON {} {} FROM {}').format(sql.SQL(kind), items, role))
            cursor.execute(sql.SQL('GRANT {} ON {} {} TO {}').format(sql.SQL(grant), sql.SQL(kind), items, role))
    cursor.execute(sql.SQL('SET LOCAL ROLE {}').format(role))
    if not runtime_role_is_restricted(cursor):
        raise RuntimeError('The runtime login has privileges outside the expected policy.')


def provision_and_migrate(owner, migration, runtime):
    with closing(connect(host=owner.host, port=owner.port, dbname=owner.database, user=owner.username,
                         password=owner.password, connect_timeout=5)) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)', (MIGRATION_LOCK,))
            if not cursor.fetchone()[0]:
                raise RuntimeError('Another database deployment is already in progress.')
            prepare(cursor, owner, migration, runtime)
            connection.commit()
            # Alembic is invoked with only its own database credentials.
            env = {key: value for key, value in os.environ.items()
                   if key not in {'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB',
                                  'MIGRATION_DATABASE_URL', 'RUNTIME_DATABASE_URL'}}
            env['DATABASE_URL'] = migration.render_as_string(hide_password=False)
            env['PGOPTIONS'] = '-c lock_timeout=5000'
            subprocess.run(['alembic', 'upgrade', 'head'], env=env, check=True)
            grant_runtime_access(cursor, migration, runtime)
            connection.commit()


if __name__ == '__main__':
    owner = make_url(os.environ['DATABASE_URL'])
    try:
        provision_and_migrate(owner, *validate_database_roles(owner))
    except Exception as error:
        # Driver diagnostics can contain the credential-setting statement.
        raise SystemExit(f'Unable to prepare the database release ({type(error).__name__}).') from None
