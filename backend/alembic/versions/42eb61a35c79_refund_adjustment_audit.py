"""Record owner-authorized shipping and goodwill adjustments on returns."""
from alembic import op
import sqlalchemy as sa

revision = '42eb61a35c79'
down_revision = '50b926ce4fe3'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('order_returns', sa.Column('refund_adjustment_minor', sa.Integer()))
    op.add_column('order_returns', sa.Column('refund_adjustment_kind', sa.String(12)))
    op.add_column('order_returns', sa.Column('refund_adjustment_reason', sa.String(500)))
    op.add_column('order_returns', sa.Column('refund_adjusted_by_id', sa.Uuid()))
    op.create_foreign_key('fk_order_returns_refund_adjusted_by', 'order_returns', 'user_accounts',
                          ['refund_adjusted_by_id'], ['id'], ondelete='RESTRICT')
    op.create_check_constraint('ck_order_returns_refund_adjustment', 'order_returns', """
        (refund_adjustment_minor IS NULL AND refund_adjustment_kind IS NULL
            AND refund_adjustment_reason IS NULL AND refund_adjusted_by_id IS NULL)
        OR (return_type = 'refund_bank_transfer' AND status <> 'requested'
            AND refund_adjustment_minor IS NOT NULL AND refund_adjustment_minor > 0
            AND refund_adjustment_minor <= refund_amount_minor
            AND refund_adjustment_kind IS NOT NULL AND refund_adjustment_kind IN ('shipping', 'goodwill')
            AND refund_adjustment_reason IS NOT NULL AND length(btrim(refund_adjustment_reason)) >= 5
            AND refund_adjusted_by_id IS NOT NULL)
    """)


def downgrade():
    op.drop_constraint('ck_order_returns_refund_adjustment', 'order_returns', type_='check')
    op.drop_constraint('fk_order_returns_refund_adjusted_by', 'order_returns', type_='foreignkey')
    for column in ('refund_adjusted_by_id', 'refund_adjustment_reason', 'refund_adjustment_kind',
                   'refund_adjustment_minor'):
        op.drop_column('order_returns', column)
