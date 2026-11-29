"""Phase 2 verification: database pool/timeout hardening, performance indexes, and query plans."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import uuid

from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text

from app.database import new_db_engine
from app.models.orders import Order
from app.models.supplier_finance import SupplierLedgerEntry
from app.models.suppliers import Supplier


def _load_phase2_migration():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "b9e4a2c8d1f3_performance_indexes.py"
    )
    spec = importlib.util.spec_from_file_location("phase2_perf_migration", mig_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_engine_sets_idle_in_transaction_timeout_and_pool_recycle(test_engine):
    engine = new_db_engine(
        pool_size=2,
        max_overflow=1,
        database_url=test_engine.url.render_as_string(hide_password=False),
    )
    try:
        assert engine.pool._recycle == 1800
        with engine.connect() as conn:
            idle_timeout = conn.scalar(text("SHOW idle_in_transaction_session_timeout"))
            lock_timeout = conn.scalar(text("SHOW lock_timeout"))
            stmt_timeout = conn.scalar(text("SHOW statement_timeout"))
            assert idle_timeout == "30s"
            assert lock_timeout == "5s"
            assert stmt_timeout == "30s"
    finally:
        engine.dispose()


def test_phase2_migration_creates_indexes_uses_index_plans_and_downgrades(test_engine):
    mig = _load_phase2_migration()

    with test_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig.upgrade()

    try:
        with test_engine.connect() as conn:
            index_names = {
                row[0]
                for row in conn.execute(
                    text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
                )
            }
            for expected_name, _ddl in mig._BTREE_INDEXES:
                assert expected_name in index_names, f"Missing index {expected_name}"

            has_trgm = bool(
                conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'"))
            )
            if has_trgm:
                for trgm_name, _ddl in mig._TRGM_INDEXES:
                    assert trgm_name in index_names, f"Missing trigram index {trgm_name}"

        with test_engine.begin() as conn:
            supplier_id = uuid.uuid4()
            conn.execute(
                Supplier.__table__.insert(),
                {
                    "id": supplier_id,
                    "name": "Test Sup",
                    "slug": f"test-sup-{supplier_id.hex[:8]}",
                    "status": "active",
                    "supplier_type": "external_vendor",
                },
            )
            now = datetime.now(timezone.utc)
            conn.execute(
                Order.__table__.insert(),
                [
                    {
                        "id": uuid.uuid4(),
                        "order_number": f"AZ-P2-{i:04d}",
                        "customer_name": f"Customer {i}",
                        "customer_phone": f"0300{1000000 + i:07d}",
                        "shipping_address_line1": "Street 1",
                        "shipping_city": "Lahore",
                        "shipping_province": "Punjab",
                        "subtotal_minor": 1000,
                        "shipping_fee_minor": 200,
                        "discount_amount_minor": 0,
                        "total_minor": 1200,
                        "payment_method": "cod",
                        "payment_status": "pending",
                        "order_status": "placed" if i % 2 == 0 else "confirmed",
                        "payment_review_status": "none",
                        "placed_at": now,
                    }
                    for i in range(40)
                ],
            )
            conn.execute(
                SupplierLedgerEntry.__table__.insert(),
                [
                    {
                        "id": uuid.uuid4(),
                        "supplier_id": supplier_id,
                        "entry_type": "charge",
                        "amount_minor": 500,
                        "direction": "credit",
                        "reference": f"REF-{i}",
                        "effective_date": now.date(),
                        "status": "posted",
                        "recorded_at": now,
                    }
                    for i in range(25)
                ],
            )
            conn.execute(text("ANALYZE orders"))
            conn.execute(text("ANALYZE supplier_ledger_entries"))
            conn.execute(text("ANALYZE products"))

            conn.execute(text("SET LOCAL enable_seqscan = off"))

            orders_plan = "\n".join(
                conn.scalars(
                    text(
                        "EXPLAIN SELECT id FROM orders "
                        "WHERE order_status = 'placed' "
                        "ORDER BY placed_at DESC, id ASC LIMIT 20"
                    )
                ).all()
            )
            assert "idx_orders_status_placed_id" in orders_plan

            ledger_plan = "\n".join(
                conn.scalars(
                    text(
                        "EXPLAIN SELECT id FROM supplier_ledger_entries "
                        "WHERE supplier_id = :sid "
                        "ORDER BY effective_date DESC, recorded_at DESC LIMIT 20"
                    ),
                    {"sid": supplier_id},
                ).all()
            )
            assert "idx_supplier_ledger_sup_eff_rec" in ledger_plan

            catalog_plan = "\n".join(
                conn.scalars(
                    text(
                        "EXPLAIN SELECT id FROM products "
                        "WHERE status = 'published' AND is_active = true "
                        "ORDER BY created_at DESC LIMIT 20"
                    )
                ).all()
            )
            assert "idx_products_published_created" in catalog_plan

            if has_trgm:
                trgm_plan = "\n".join(
                    conn.scalars(
                        text(
                            "EXPLAIN SELECT id FROM orders "
                            "WHERE customer_phone ILIKE '%1000019%'"
                        )
                    ).all()
                )
                assert "idx_orders_customer_phone_trgm" in trgm_plan

            # Keep disposable test tables clean for subsequent tests
            conn.execute(text("DELETE FROM supplier_ledger_entries"))
            conn.execute(text("DELETE FROM orders"))
            conn.execute(text("DELETE FROM suppliers WHERE id = :id"), {"id": supplier_id})
    finally:
        with test_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.downgrade()

    with test_engine.connect() as conn:
        remaining = {
            row[0]
            for row in conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            )
        }
        for name, _ddl in mig._BTREE_INDEXES + mig._TRGM_INDEXES:
            assert name not in remaining, f"Index {name} remained after downgrade()"

