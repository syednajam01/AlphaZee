"""Add karachi_shipping_fee_minor to store_settings and dedicated customers directory table.

Revision ID: d9e4f2a1b6c3
Revises: c8d3e1a9b4f2
Create Date: 2026-12-11 10:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "d9e4f2a1b6c3"
down_revision = "c8d3e1a9b4f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Karachi vs Other Cities shipping rates on store_settings
    op.add_column(
        "store_settings",
        sa.Column(
            "karachi_shipping_fee_minor",
            sa.Integer(),
            nullable=False,
            server_default="20000",
        ),
    )
    op.create_check_constraint(
        "ck_store_settings_karachi_shipping_non_neg",
        "store_settings",
        "karachi_shipping_fee_minor >= 0",
    )
    # Upgrade legacy default 200 PKR flat rate to 300 PKR for Other Cities while Karachi stays 200 PKR
    op.execute(
        "UPDATE store_settings SET standard_shipping_fee_minor = 30000 "
        "WHERE standard_shipping_fee_minor = 20000"
    )

    # 2. Dedicated customers directory table
    op.create_table(
        "customers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("phone", sa.String(length=50), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("last_address_line1", sa.String(length=300), nullable=True),
        sa.Column("last_address_line2", sa.String(length=300), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=True),
        sa.Column("province", sa.String(length=100), nullable=True),
        sa.Column("postal_code", sa.String(length=20), nullable=True),
        sa.Column(
            "risk_flag",
            sa.String(length=32),
            server_default=sa.text("'normal'"),
            nullable=False,
        ),
        sa.Column("admin_notes", sa.Text(), nullable=True),
        sa.Column("first_order_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_order_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "risk_flag IN ('normal', 'vip', 'watchlist')",
            name="ck_customers_risk_flag",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_customers_phone", "customers", ["phone"], unique=True)
    op.create_index("ix_customers_city", "customers", ["city"], unique=False)
    op.create_index("ix_customers_risk_flag", "customers", ["risk_flag"], unique=False)
    op.create_index("ix_customers_last_order_at", "customers", ["last_order_at"], unique=False)

    # 3. Link orders -> customers
    op.add_column(
        "orders",
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_orders_customer_id",
        "orders",
        "customers",
        ["customer_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("idx_orders_customer_id", "orders", ["customer_id"], unique=False)

    # 4. Safe additive backfill of existing orders into customers (grouped by customer_phone)
    op.execute(
        """
        INSERT INTO customers (
            phone,
            full_name,
            email,
            last_address_line1,
            last_address_line2,
            city,
            province,
            postal_code,
            first_order_at,
            last_order_at
        )
        SELECT DISTINCT ON (o.customer_phone)
            o.customer_phone,
            o.customer_name,
            o.customer_email,
            o.shipping_address_line1,
            o.shipping_address_line2,
            o.shipping_city,
            o.shipping_province,
            o.shipping_postal_code,
            agg.first_order_at,
            agg.last_order_at
        FROM orders o
        JOIN (
            SELECT
                customer_phone,
                MIN(placed_at) AS first_order_at,
                MAX(placed_at) AS last_order_at
            FROM orders
            GROUP BY customer_phone
        ) agg ON agg.customer_phone = o.customer_phone
        ORDER BY o.customer_phone, o.placed_at DESC, o.id DESC
        ON CONFLICT (phone) DO NOTHING
        """
    )
    op.execute(
        """
        UPDATE orders o
        SET customer_id = c.id
        FROM customers c
        WHERE o.customer_phone = c.phone
          AND o.customer_id IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index("idx_orders_customer_id", table_name="orders")
    op.drop_constraint("fk_orders_customer_id", "orders", type_="foreignkey")
    op.drop_column("orders", "customer_id")

    op.drop_index("ix_customers_last_order_at", table_name="customers")
    op.drop_index("ix_customers_risk_flag", table_name="customers")
    op.drop_index("ix_customers_city", table_name="customers")
    op.drop_index("ix_customers_phone", table_name="customers")
    op.drop_table("customers")

    op.drop_constraint(
        "ck_store_settings_karachi_shipping_non_neg",
        "store_settings",
        type_="check",
    )
    op.drop_column("store_settings", "karachi_shipping_fee_minor")
