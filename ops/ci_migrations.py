"""Migration checks use only newly allocated loopback PostgreSQL databases."""
import os
from hashlib import sha256
from pathlib import Path
import secrets
import subprocess
import sys
from time import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.services.checkout_attempts import prune_checkout_abandonments


def verify_checkout_guard(engine):
    session_hash = 'a' * 64

    def key(issued_at):
        prefix = f'chk2_{issued_at}_{secrets.token_hex(11)}'
        tag = sha256(f'{session_hash}:{prefix}'.encode()).hexdigest()[:24]
        return f'{prefix}_{tag}'

    fresh, abandoned, expired = key(int(time())), key(int(time())), key(int(time()) - 86_401)
    insert_order = text("""
        INSERT INTO orders (order_number, customer_name, customer_phone, shipping_address_line1,
            shipping_city, shipping_province, payment_method, subtotal_minor, total_minor,
            idempotency_key, checkout_session_hash)
        VALUES (:number, 'SAMPLE', '03001234567', 'SAMPLE Street', 'Lahore', 'Punjab',
            'cod', 100, 100, :key, :session_hash)
    """)
    with engine.connect() as connection:
        connection.execute(text("""
            INSERT INTO abandoned_checkout_attempts (key, session_hash, expires_at)
            VALUES (:key, :session_hash, now() + interval '1 day')
        """), {'key': abandoned, 'session_hash': session_hash})
        connection.execute(insert_order, {'number': 'SAMPLE-FRESH', 'key': fresh, 'session_hash': session_hash})
        for candidate, candidate_session in ((abandoned, session_hash), (expired, session_hash), (fresh, 'b' * 64)):
            try:
                with connection.begin_nested():
                    connection.execute(insert_order,
                        {'number': 'SAMPLE-BLOCKED', 'key': candidate, 'session_hash': candidate_session})
            except IntegrityError as error:
                assert error.orig.diag.constraint_name == 'guard_checkout_attempt_insert'
            else:
                raise AssertionError('The database accepted a closed or foreign checkout attempt')
        connection.execute(text("""
            INSERT INTO abandoned_checkout_attempts (key, session_hash, expires_at)
            VALUES (:key, :session_hash, now() - interval '1 minute')
        """), {'key': expired, 'session_hash': session_hash})
        with Session(bind=connection) as db:
            prune_checkout_abandonments(db, batch_size=1)
        assert connection.execute(text("SELECT key FROM abandoned_checkout_attempts")).scalars().all() == [abandoned]
    print('PASS: migrated database fences abandoned, expired and cross-session order inserts')


def seed_legacy_supplier_references(engine):
    with engine.begin() as connection:
        supplier = connection.scalar(text("""
            INSERT INTO suppliers (name, slug, status)
            VALUES ('SAMPLE Reference Review', 'sample-reference-review', 'active') RETURNING id
        """))
        connection.execute(text("""
            INSERT INTO supplier_ledger_entries
                (supplier_id, entry_type, amount_minor, direction, reference, effective_date)
            VALUES (:supplier, 'payment', 5000, 'debit', 'SAMPLE-MOVEMENT-1', CURRENT_DATE),
                   (:supplier, 'advance', 6000, 'debit', ' sample-movement-1 ', CURRENT_DATE)
        """), {'supplier': supplier})
    return supplier


def verify_supplier_cash_reference_migration(engine, supplier):
    with engine.begin() as connection:
        rows = connection.execute(text("""
            SELECT amount_minor, reference, legacy_duplicate_reference FROM supplier_ledger_entries
            WHERE supplier_id = :supplier ORDER BY amount_minor
        """), {'supplier': supplier}).all()
        assert [tuple(row[:2]) for row in rows] == [(5000, 'SAMPLE-MOVEMENT-1'), (6000, ' sample-movement-1 ')]
        assert sorted(row[2] for row in rows) == [False, True]
        try:
            with connection.begin_nested():
                connection.execute(text("""
                    INSERT INTO supplier_ledger_entries
                        (supplier_id, entry_type, amount_minor, direction, reference, effective_date)
                    VALUES (:supplier, 'advance', 1000, 'debit', 'sample-movement-1', CURRENT_DATE)
                """), {'supplier': supplier})
        except IntegrityError as error:
            assert error.orig.diag.constraint_name == 'uq_supplier_ledger_cash_reference'
        else:
            raise AssertionError('The migrated database allowed another legacy cash reference')
    print('PASS: legacy cash entries retained their original amounts and references and an old-style duplicate was rejected')


def main():
    url = make_url(os.environ['DATABASE_URL'])
    if url.host not in {'127.0.0.1', 'localhost'} or url.query or url.get_backend_name() != 'postgresql':
        raise RuntimeError('CI migrations require loopback PostgreSQL without query overrides')
    config = Config(str(ROOT / 'backend/alembic.ini'))
    config.set_main_option('script_location', str(ROOT / 'backend/alembic'))
    heads = ScriptDirectory.from_config(config).get_heads()
    if len(heads) != 1:
        raise RuntimeError('Exactly one Alembic head is required')
    name = 'alphazee_ci_migrate_' + secrets.token_hex(6) + '_test'
    admin = create_engine(url.set(database='postgres'), isolation_level='AUTOCOMMIT')
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    target = url.set(database=name)
    env = dict(os.environ, DATABASE_URL=target.render_as_string(hide_password=False), APP_ENV='test',
               TEST_CHECKOUT_ENABLED='false', PRODUCTION_CHECKOUT_ENABLED='false', CHECKOUT_LAB='false')
    def migrate(*args):
        subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=ROOT / 'backend', env=env, check=True)
    try:
        migrate('upgrade', '42eb61a35c79')
        engine = create_engine(target)
        supplier = seed_legacy_supplier_references(engine)
        migrate('upgrade', 'head')
        with engine.connect() as connection:
            assert connection.scalar(text('SELECT version_num FROM alembic_version')) == heads[0]
        verify_checkout_guard(engine)
        verify_supplier_cash_reference_migration(engine, supplier)
        engine.dispose()
        # Reversible vendor/finance upgrade path, never a production downgrade.
        migrate('downgrade', '6e4a2b8d0c1f')
        migrate('upgrade', 'head')
        print('PASS: clean upgrade and supported downgrade/re-upgrade on disposable DB')
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()

if __name__ == '__main__':
    main()
