"""Keep abandoned checkout attempts closed across a compatible API rollback."""
from alembic import op
import sqlalchemy as sa

revision = '1c18bfd312fe'
down_revision = '75a4e1d2cb90'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'abandoned_checkout_attempts',
        sa.Column('key', sa.String(64), primary_key=True),
        sa.Column('session_hash', sa.String(64), primary_key=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_abandoned_checkout_attempts_expires_at',
                    'abandoned_checkout_attempts', ['expires_at'])
    op.execute("""
        CREATE FUNCTION guard_checkout_attempt_insert() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE issued_at timestamptz;
        BEGIN
            IF NEW.checkout_session_hash IS NULL
               OR NEW.idempotency_key !~ '^chk2_[0-9]{10}_[0-9a-f]{22}_[0-9a-f]{24}$'
               OR right(NEW.idempotency_key, 24) != left(encode(sha256(convert_to(
                   NEW.checkout_session_hash || ':' || left(NEW.idempotency_key, 38), 'UTF8'
               )), 'hex'), 24) THEN
                RAISE EXCEPTION 'Invalid checkout attempt'
                    USING ERRCODE = '23514', CONSTRAINT = 'guard_checkout_attempt_insert';
            END IF;
            issued_at := to_timestamp(substring(NEW.idempotency_key, 6, 10)::bigint);
            IF issued_at + interval '24 hours' <= statement_timestamp()
               OR issued_at > statement_timestamp() + interval '5 minutes'
               OR EXISTS (
                   SELECT 1 FROM public.abandoned_checkout_attempts
                   WHERE key = NEW.idempotency_key AND session_hash = NEW.checkout_session_hash
               ) THEN
                RAISE EXCEPTION 'Checkout attempt has ended'
                    USING ERRCODE = '23514', CONSTRAINT = 'guard_checkout_attempt_insert';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER guard_checkout_attempt_insert
        BEFORE INSERT ON orders FOR EACH ROW
        WHEN (left(NEW.idempotency_key, 5) = 'chk2_')
        EXECUTE FUNCTION guard_checkout_attempt_insert()
    """)


def downgrade():
    op.execute('DROP TRIGGER guard_checkout_attempt_insert ON orders')
    op.execute('DROP FUNCTION guard_checkout_attempt_insert()')
    op.drop_table('abandoned_checkout_attempts')
