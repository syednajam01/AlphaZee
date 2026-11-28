"""Persist private order report export jobs and bounded results."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '50b926ce4fe3'
down_revision = '1c18bfd312fe'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'order_report_exports',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('user_accounts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('filters', JSONB(), nullable=False),
        sa.Column('state', sa.String(12), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('lease_id', sa.Uuid()),
        sa.Column('snapshot_at', sa.DateTime(timezone=True)),
        sa.Column('failure', sa.String(24)),
        sa.Column('csv_gzip', sa.LargeBinary()),
        sa.Column('csv_size', sa.Integer()),
        sa.CheckConstraint("state IN ('queued', 'running', 'ready', 'failed')", name='ck_order_report_export_state'),
    )
    op.create_index('ix_order_report_exports_owner_created', 'order_report_exports', ['owner_id', 'created_at', 'id'])
    op.create_index('ix_order_report_exports_waiting', 'order_report_exports', ['available_at', 'id'],
                    postgresql_where=sa.text("state IN ('queued', 'running')"))
    op.create_index('ix_order_report_exports_expires_at', 'order_report_exports', ['expires_at'])


def downgrade():
    op.drop_table('order_report_exports')
