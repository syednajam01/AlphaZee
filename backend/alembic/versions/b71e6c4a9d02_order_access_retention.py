"""Index expired order access sessions and throttle buckets for bounded pruning."""

from alembic import op

revision = 'b71e6c4a9d02'
down_revision = 'c9d8e7f6a5b4'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_index('ix_order_access_sessions_expires_at', 'order_access_sessions', ['expires_at'])
    op.create_index('ix_order_access_attempts_window_started_at', 'order_access_attempts', ['window_started_at'])


def downgrade():
    op.drop_index('ix_order_access_attempts_window_started_at', table_name='order_access_attempts')
    op.drop_index('ix_order_access_sessions_expires_at', table_name='order_access_sessions')
