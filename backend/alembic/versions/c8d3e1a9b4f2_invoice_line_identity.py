"""Add cross-operator invoice_line_ref uniqueness for supplier charges/credits and business expenses.

Revision ID: c8d3e1a9b4f2
Revises: b9e4a2c8d1f3
Create Date: 2026-11-29 12:45:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "c8d3e1a9b4f2"
down_revision = "b9e4a2c8d1f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("supplier_ledger_entries", sa.Column("invoice_line_ref", sa.String(length=80), nullable=True))
    op.add_column("business_expenses", sa.Column("invoice_line_ref", sa.String(length=80), nullable=True))

    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_ledger_invoice_line "
        "ON supplier_ledger_entries "
        "(supplier_id, entry_type, lower(btrim(reference)), lower(btrim(invoice_line_ref))) "
        "WHERE status = 'posted' AND entry_type IN ('charge', 'credit_note') AND invoice_line_ref IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_business_expenses_invoice_line "
        "ON business_expenses "
        "(lower(btrim(payee)), category, lower(btrim(reference)), lower(btrim(invoice_line_ref))) "
        "WHERE reference IS NOT NULL AND invoice_line_ref IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_business_expenses_invoice_line")
    op.execute("DROP INDEX IF EXISTS uq_supplier_ledger_invoice_line")
    op.drop_column("business_expenses", "invoice_line_ref")
    op.drop_column("supplier_ledger_entries", "invoice_line_ref")

