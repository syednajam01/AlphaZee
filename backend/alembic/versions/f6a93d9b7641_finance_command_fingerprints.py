"""Persist fingerprints for retry-safe owner finance mutations."""
from alembic import op
import sqlalchemy as sa

revision = 'f6a93d9b7641'
down_revision = 'bb198cada45d'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('supplier_ledger_entries', sa.Column('request_fingerprint', sa.String(64)))
    op.add_column('business_expenses', sa.Column('idempotency_key', sa.String(100)))
    op.add_column('business_expenses', sa.Column('request_fingerprint', sa.String(64)))
    op.create_unique_constraint('uq_business_expenses_idempotency_key', 'business_expenses', ['idempotency_key'])


def downgrade():
    op.drop_constraint('uq_business_expenses_idempotency_key', 'business_expenses', type_='unique')
    op.drop_column('business_expenses', 'request_fingerprint')
    op.drop_column('business_expenses', 'idempotency_key')
    op.drop_column('supplier_ledger_entries', 'request_fingerprint')
