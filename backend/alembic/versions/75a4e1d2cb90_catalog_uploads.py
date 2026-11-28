"""Track direct catalog uploads separately from published media assets."""

from alembic import op
import sqlalchemy as sa


revision = '75a4e1d2cb90'
down_revision = 'f6a93d9b7641'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'catalog_uploads',
        sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('user_accounts.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('original_name', sa.String(200), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('byte_size', sa.BigInteger(), nullable=False),
        sa.Column('state', sa.String(10), nullable=False),
        sa.Column('original_etag', sa.String(100)),
        sa.Column('failure_reason', sa.Text()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint('byte_size BETWEEN 1 AND 5368709120', name='ck_catalog_upload_size'),
        sa.CheckConstraint("state IN ('uploading', 'queued', 'processing', 'ready', 'failed')", name='ck_catalog_upload_state'),
    )
    op.create_index('ix_catalog_upload_owner_state', 'catalog_uploads', ['owner_id', 'state'])
    op.create_index('ix_catalog_upload_queue', 'catalog_uploads', ['state', 'created_at'])


def downgrade():
    op.drop_table('catalog_uploads')
