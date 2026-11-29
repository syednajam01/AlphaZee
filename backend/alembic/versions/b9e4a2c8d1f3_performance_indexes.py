"""Add composite filter/sort indexes, missing FK indexes, and conditional pg_trgm search indexes.

Revision ID: b9e4a2c8d1f3
Revises: ae2d6c914e37
Create Date: 2026-11-29 09:20:00.000000
"""

from alembic import op


revision = "b9e4a2c8d1f3"
down_revision = "ae2d6c914e37"
branch_labels = None
depends_on = None


_BTREE_INDEXES: list[tuple[str, str]] = [
    (
        "idx_orders_status_placed_id",
        "CREATE INDEX IF NOT EXISTS idx_orders_status_placed_id "
        "ON orders (order_status, placed_at DESC, id ASC)",
    ),
    (
        "idx_supplier_ledger_sup_eff_rec",
        "CREATE INDEX IF NOT EXISTS idx_supplier_ledger_sup_eff_rec "
        "ON supplier_ledger_entries (supplier_id, effective_date DESC, recorded_at DESC)",
    ),
    (
        "idx_products_published_created",
        "CREATE INDEX IF NOT EXISTS idx_products_published_created "
        "ON products (created_at DESC) WHERE status = 'published' AND is_active = true",
    ),
    (
        "idx_products_public_catalog",
        "CREATE INDEX IF NOT EXISTS idx_products_public_catalog "
        "ON products (collection_id, created_at DESC) "
        "WHERE status = 'published' AND is_active = true",
    ),
    (
        "idx_products_collection_id",
        "CREATE INDEX IF NOT EXISTS idx_products_collection_id "
        "ON products (collection_id) WHERE collection_id IS NOT NULL",
    ),
    (
        "idx_product_media_variant_id",
        "CREATE INDEX IF NOT EXISTS idx_product_media_variant_id "
        "ON product_media (variant_id) WHERE variant_id IS NOT NULL",
    ),
    (
        "idx_order_returns_order_line_id",
        "CREATE INDEX IF NOT EXISTS idx_order_returns_order_line_id "
        "ON order_returns (order_line_id)",
    ),
    (
        "idx_order_returns_exchange_variant_id",
        "CREATE INDEX IF NOT EXISTS idx_order_returns_exchange_variant_id "
        "ON order_returns (exchange_variant_id) WHERE exchange_variant_id IS NOT NULL",
    ),
    (
        "idx_supplier_ledger_order_line_id",
        "CREATE INDEX IF NOT EXISTS idx_supplier_ledger_order_line_id "
        "ON supplier_ledger_entries (order_line_id) WHERE order_line_id IS NOT NULL",
    ),
    (
        "idx_supplier_ledger_shipment_id",
        "CREATE INDEX IF NOT EXISTS idx_supplier_ledger_shipment_id "
        "ON supplier_ledger_entries (shipment_id) WHERE shipment_id IS NOT NULL",
    ),
    (
        "idx_supplier_ledger_reversal_entry_id",
        "CREATE INDEX IF NOT EXISTS idx_supplier_ledger_reversal_entry_id "
        "ON supplier_ledger_entries (reversal_entry_id) WHERE reversal_entry_id IS NOT NULL",
    ),
    (
        "idx_owned_stock_allocations_lot_id",
        "CREATE INDEX IF NOT EXISTS idx_owned_stock_allocations_lot_id "
        "ON owned_stock_allocations (lot_id)",
    ),
    (
        "idx_media_assets_poster_id",
        "CREATE INDEX IF NOT EXISTS idx_media_assets_poster_id "
        "ON media_assets (poster_id) WHERE poster_id IS NOT NULL",
    ),
    (
        "idx_hero_slides_image_asset_id",
        "CREATE INDEX IF NOT EXISTS idx_hero_slides_image_asset_id "
        "ON hero_slides (image_asset_id) WHERE image_asset_id IS NOT NULL",
    ),
    (
        "idx_hero_slides_poster_asset_id",
        "CREATE INDEX IF NOT EXISTS idx_hero_slides_poster_asset_id "
        "ON hero_slides (poster_asset_id) WHERE poster_asset_id IS NOT NULL",
    ),
    (
        "idx_hero_slides_video_asset_id",
        "CREATE INDEX IF NOT EXISTS idx_hero_slides_video_asset_id "
        "ON hero_slides (video_asset_id) WHERE video_asset_id IS NOT NULL",
    ),
    (
        "idx_collections_image_media_id",
        "CREATE INDEX IF NOT EXISTS idx_collections_image_media_id "
        "ON collections (image_media_id) WHERE image_media_id IS NOT NULL",
    ),
    (
        "idx_collections_hover_image_media_id",
        "CREATE INDEX IF NOT EXISTS idx_collections_hover_image_media_id "
        "ON collections (hover_image_media_id) WHERE hover_image_media_id IS NOT NULL",
    ),
]

_TRGM_INDEXES: list[tuple[str, str]] = [
    (
        "idx_orders_order_number_trgm",
        "CREATE INDEX IF NOT EXISTS idx_orders_order_number_trgm "
        "ON orders USING gin (order_number gin_trgm_ops)",
    ),
    (
        "idx_orders_customer_phone_trgm",
        "CREATE INDEX IF NOT EXISTS idx_orders_customer_phone_trgm "
        "ON orders USING gin (customer_phone gin_trgm_ops)",
    ),
    (
        "idx_orders_customer_name_trgm",
        "CREATE INDEX IF NOT EXISTS idx_orders_customer_name_trgm "
        "ON orders USING gin (customer_name gin_trgm_ops)",
    ),
    (
        "idx_products_title_trgm",
        "CREATE INDEX IF NOT EXISTS idx_products_title_trgm "
        "ON products USING gin (title gin_trgm_ops) WHERE title IS NOT NULL",
    ),
    (
        "idx_variants_sku_trgm",
        "CREATE INDEX IF NOT EXISTS idx_variants_sku_trgm "
        "ON variants USING gin (sku gin_trgm_ops)",
    ),
]


def upgrade() -> None:
    for _name, ddl in _BTREE_INDEXES:
        op.execute(ddl)

    # Enable pg_trgm only when permitted (e.g., Azure allowlisted extension); never fail deploy if disallowed.
    op.execute(
        """
        DO $$
        BEGIN
            CREATE EXTENSION IF NOT EXISTS pg_trgm;
        EXCEPTION
            WHEN insufficient_privilege OR feature_not_supported OR undefined_file THEN
                NULL;
        END
        $$;
        """
    )

    trgm_statements = "\n".join(f"        EXECUTE '{ddl}';" for _name, ddl in _TRGM_INDEXES)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
{trgm_statements}
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    for name, _ddl in reversed(_TRGM_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for name, _ddl in reversed(_BTREE_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")

