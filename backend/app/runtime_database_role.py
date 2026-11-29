"""Check effective permissions before accepting a production runtime connection."""


def runtime_role_is_restricted(cursor):
    cursor.execute("""
        SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
            OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role.oid)
            OR has_database_privilege(current_database(), 'CREATE')
            OR has_schema_privilege('public', 'CREATE')
            OR NOT has_schema_privilege('public', 'USAGE')
            OR COALESCE(has_table_privilege(to_regclass('public.alembic_version'),
                'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'), true)
            OR COALESCE(has_any_column_privilege(to_regclass('public.alembic_version'),
                'SELECT, INSERT, UPDATE, REFERENCES'), true)
            OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relowner = role.oid)
            OR EXISTS (SELECT 1 FROM pg_type WHERE typnamespace = 'public'::regnamespace AND typowner = role.oid)
            OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proowner = role.oid)
        )
        FROM pg_roles AS role WHERE rolname = current_user
    """)
    return bool(cursor.fetchone()[0])
