"""Enforce one posted supplier cash movement per direction and reference."""
from alembic import op
import sqlalchemy as sa

revision = '73f2bac409e1'
down_revision = '42eb61a35c79'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('supplier_ledger_entries', sa.Column(
        'legacy_duplicate_reference', sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
    # Preserve recorded money and references. Keep one index entry per existing
    # collision so old writers also reject a new duplicate after the upgrade.
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (
                PARTITION BY supplier_id, CASE WHEN entry_type = 'refund_received' THEN 'incoming' ELSE 'outgoing' END,
                             lower(regexp_replace(reference, '^[[:space:]]+|[[:space:]]+$', '', 'g'))
                ORDER BY recorded_at, id
            ) AS ordinal
            FROM supplier_ledger_entries
            WHERE status = 'posted' AND entry_type IN ('payment', 'advance', 'refund_received')
        )
        UPDATE supplier_ledger_entries AS entry SET legacy_duplicate_reference = true
        FROM ranked WHERE ranked.id = entry.id AND ranked.ordinal > 1
    """)
    op.create_index(
        'uq_supplier_ledger_cash_reference', 'supplier_ledger_entries',
        ['supplier_id', sa.text("(CASE WHEN entry_type = 'refund_received' THEN 'incoming' ELSE 'outgoing' END)"),
         sa.text("lower(regexp_replace(reference, '^[[:space:]]+|[[:space:]]+$', '', 'g'))")],
        unique=True,
        postgresql_where=sa.text("status = 'posted' AND entry_type IN ('payment', 'advance', 'refund_received') "
                                 "AND NOT legacy_duplicate_reference"),
    )


def downgrade():
    op.drop_index('uq_supplier_ledger_cash_reference', table_name='supplier_ledger_entries')
    op.drop_column('supplier_ledger_entries', 'legacy_duplicate_reference')
