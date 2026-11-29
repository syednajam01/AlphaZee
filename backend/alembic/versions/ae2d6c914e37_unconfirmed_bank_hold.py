"""Store expiry and release times for new, unconfirmed bank orders."""
from alembic import op
import sqlalchemy as sa

revision = 'ae2d6c914e37'
down_revision = '73f2bac409e1'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('orders', sa.Column('unconfirmed_hold_expires_at', sa.DateTime(timezone=True)))
    op.add_column('orders', sa.Column('hold_released_at', sa.DateTime(timezone=True)))
    op.create_index('idx_orders_unconfirmed_hold', 'orders', ['unconfirmed_hold_expires_at', 'id'],
                    postgresql_where=sa.text("unconfirmed_hold_expires_at IS NOT NULL AND order_status = 'placed'"))


def downgrade():
    op.drop_index('idx_orders_unconfirmed_hold', table_name='orders')
    op.drop_column('orders', 'hold_released_at')
    op.drop_column('orders', 'unconfirmed_hold_expires_at')
