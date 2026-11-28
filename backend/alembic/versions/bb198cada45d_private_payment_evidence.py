"""Store captured payment evidence apart from public media and receipt metadata."""
from alembic import op
import sqlalchemy as sa

revision = 'bb198cada45d'
down_revision = 'b71e6c4a9d02'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'private_payment_evidence',
        sa.Column('receipt_id', sa.Uuid, sa.ForeignKey('payment_receipts.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('content_type', sa.String(32), nullable=False),
        sa.Column('content', sa.LargeBinary, nullable=False),
        sa.CheckConstraint('octet_length(content) BETWEEN 1 AND 8388608', name='ck_payment_evidence_size'),
    )


def downgrade():
    op.drop_table('private_payment_evidence')
