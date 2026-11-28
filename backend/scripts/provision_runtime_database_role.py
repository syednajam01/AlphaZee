"""Grant a dedicated API role data access after the owner applies migrations."""
import os

from psycopg2 import connect, sql
from sqlalchemy.engine import make_url

from check_production_deployment import validate_runtime_url


def provision(owner, runtime):
    with connect(host=owner.host, port=owner.port, dbname=owner.database, user=owner.username,
                 password=owner.password, connect_timeout=5) as connection:
        with connection.cursor() as cursor:
            role = sql.Identifier(runtime.username)
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            cursor.execute('SELECT oid FROM pg_roles WHERE rolname = %s', (runtime.username,))
            existing = cursor.fetchone()
            if existing is not None:
                cursor.execute('SELECT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=%s)', (existing[0],))
                if cursor.fetchone()[0]:
                    raise RuntimeError('The dedicated API role must have no inherited database roles.')
            action = sql.SQL('ALTER ROLE') if existing else sql.SQL('CREATE ROLE')
            cursor.execute(sql.SQL('{} {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD %s')
                           .format(action, role), (runtime.password,))
            cursor.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(owner.database), role))
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(role))
            cursor.execute(sql.SQL('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(role))
            cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename<>'alembic_version'")
            tables = [sql.Identifier('public', name) for name, in cursor.fetchall()]
            cursor.execute(sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}')
                           .format(sql.SQL(', ').join(tables), role))
            cursor.execute(sql.SQL('REVOKE ALL ON public.alembic_version FROM {}').format(role))
            cursor.execute(sql.SQL('SET LOCAL ROLE {}').format(role))
            cursor.execute("SELECT has_schema_privilege(current_user, 'public', 'CREATE'), "
                           "has_table_privilege(current_user, 'public.alembic_version', 'UPDATE')")
            if any(cursor.fetchone()):
                raise RuntimeError('The API role has schema or migration privileges. Review ownership and PUBLIC grants.')


if __name__ == '__main__' and (runtime_url := os.environ.get('RUNTIME_DATABASE_URL')):
    owner = make_url(os.environ['DATABASE_URL'])
    try:
        provision(owner, validate_runtime_url(owner, runtime_url))
    except Exception as error:
        # Driver diagnostics can contain the credential-setting statement.
        raise SystemExit(f'Unable to provision the API database role ({type(error).__name__}).') from None
