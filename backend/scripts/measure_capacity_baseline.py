"""Reproducible PostgreSQL-backed capacity, queued export, and cleanup lag benchmark (disposable _test DB only)."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, StockReservation, SupplierVariant
from app.models.order_access import AbandonedCheckoutAttempt, OrderAccessAttempt
from app.models.orders import Order
from app.models.report_exports import OrderReportExport
from app.models.suppliers import Supplier, UserAccount
from app.queries.inventory import adjust_inventory
from app.queries.reservations import InsufficientStockError
from app.request_context import get_runtime_telemetry
from app.services.checkout_attempts import prune_checkout_abandonments
from app.services.order_access import prune_order_access
from app.services.orders import CreateOrderDTO, OrderItemDTO, place_order
from app.services.report_exports import enqueue_order_export, run_order_export_once


def validate_benchmark_url(url_str: str) -> None:
    url = make_url(url_str)
    db_name = (url.database or "").lower()
    if (
        url.get_backend_name() != "postgresql"
        or url.host not in {"localhost", "127.0.0.1", "::1"}
        or url.query
        or db_name in {"alphazee_dev", "alphazee", "postgres"}
        or not db_name.endswith("_test")
    ):
        raise RuntimeError(
            "Capacity benchmark refuses non-disposable databases. Target loopback PostgreSQL ending with '_test'."
        )


def _percentiles_ms(samples_ms: list[float]) -> dict[str, float]:
    if not samples_ms:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    ordered = sorted(samples_ms)
    n = len(ordered)
    p50 = ordered[min(n - 1, int(0.50 * (n - 1)))]
    p95 = ordered[min(n - 1, int(0.95 * (n - 1)))]
    return {
        "count": n,
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "max_ms": round(ordered[-1], 2),
    }


def run_capacity_baseline(
    engine,
    *,
    checkout_workers: int = 8,
    export_orders: int = 500,
    cleanup_rows: int = 500,
) -> dict:
    """Measure checkout contention, background export vs probe latency, and maintenance pruning."""
    token = secrets.token_hex(4)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    col_id = f"bench-col-{token}"
    prod_id = f"bench-prod-{token}"
    sup_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    var_id = None
    sv_id = None
    created_order_ids: list[uuid.UUID] = []
    attempt_keys: list[str] = []
    abandoned_keys: list[str] = []

    with SessionFactory() as db:
        owner = UserAccount(id=owner_id, auth_subject=f"bench-owner-{token}", display_name="Bench Owner", is_active=True)
        col = Collection(id=col_id, slug=col_id, name="Bench Col", is_active=True, display_order=1)
        sup = Supplier(id=sup_id, name=f"Bench Sup {token}", slug=f"bench-sup-{token}", status="active", supplier_type="external_vendor")
        prod = Product(id=prod_id, slug=prod_id, title="Bench Kurta", collection_id=col_id, status="published", is_active=True)
        db.add_all([owner, col, sup, prod])
        db.flush()

        var = Variant(
            product_id=prod.id,
            sku=f"SKU-BENCH-{token}",
            size="M",
            color="Black",
            price_minor=200_000,
            is_active=True,
            availability=AvailabilityStatus.AVAILABLE,
        )
        db.add(var)
        db.flush()
        var_id = var.id

        sv = SupplierVariant(supplier_id=sup.id, variant_id=var.id, supplier_cost_minor=120_000, active=True)
        db.add(sv)
        db.flush()
        sv_id = sv.id

        db.add(InventoryBalance(supplier_variant_id=sv.id, on_hand=0, version=1))
        db.flush()
        # Allow exactly half of checkout_workers to succeed so both wins and conflicts are exercised
        available_units = max(1, checkout_workers // 2)
        adjust_inventory(
            db,
            supplier_variant_id=sv.id,
            actor_user_id=None,
            new_on_hand=available_units,
            reason="manual_count",
            expected_version=1,
        )
        db.commit()

    try:
        # 1. Checkout contention burst
        barrier = threading.Barrier(checkout_workers)

        def _checkout_worker(idx: int) -> tuple[str, float]:
            with SessionFactory() as db:
                barrier.wait(timeout=15)
                t0 = time.monotonic()
                try:
                    order = place_order(
                        db,
                        CreateOrderDTO(
                            customer_name=f"Bench Buyer {idx}",
                            customer_phone="03001234567",
                            shipping_address_line1="Street 1",
                            shipping_city="Lahore",
                            shipping_province="Punjab",
                            payment_method="cod",
                            items=[OrderItemDTO(variant_id=var_id, quantity=1)],
                        ),
                    )
                    db.commit()
                    created_order_ids.append(order.id)
                    return "ordered", (time.monotonic() - t0) * 1000.0
                except InsufficientStockError:
                    db.rollback()
                    return "conflict", (time.monotonic() - t0) * 1000.0

        with ThreadPoolExecutor(max_workers=checkout_workers) as pool:
            checkout_results = list(pool.map(_checkout_worker, range(checkout_workers)))

        ordered_count = sum(1 for outcome, _ in checkout_results if outcome == "ordered")
        conflict_count = sum(1 for outcome, _ in checkout_results if outcome == "conflict")
        checkout_latencies = [ms for _, ms in checkout_results]

        # 2. Seed representative orders and run queued export alongside concurrent readiness probes
        now = datetime.now(timezone.utc)
        with SessionFactory() as db:
            bulk_orders = [
                Order(
                    id=uuid.uuid4(),
                    order_number=f"AZ-B-{token}-{i:05d}",
                    customer_name="Bench Export Buyer",
                    customer_phone="03001112233",
                    shipping_address_line1="Street 2",
                    shipping_city="Karachi",
                    shipping_province="Sindh",
                    payment_method="cod",
                    payment_status="verified",
                    order_status="delivered",
                    subtotal_minor=200_000,
                    shipping_fee_minor=20_000,
                    discount_amount_minor=0,
                    total_minor=220_000,
                    placed_at=now - timedelta(minutes=i),
                )
                for i in range(export_orders)
            ]
            db.add_all(bulk_orders)
            db.flush()
            created_order_ids.extend(o.id for o in bulk_orders)
            export_job = enqueue_order_export(db, owner_id, {"benchmark_token": token})
            export_job_id = export_job.id
            db.commit()

        stop_probes = threading.Event()
        probe_latencies: list[float] = []

        def _probe_worker():
            with SessionFactory() as db:
                while not stop_probes.is_set():
                    t0 = time.monotonic()
                    db.execute(text("SELECT 1"))
                    probe_latencies.append((time.monotonic() - t0) * 1000.0)
                    time.sleep(0.01)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_probe1 = pool.submit(_probe_worker)
            f_probe2 = pool.submit(_probe_worker)
            exp_t0 = time.monotonic()
            ran = run_order_export_once(SessionFactory)
            export_ms = (time.monotonic() - exp_t0) * 1000.0
            stop_probes.set()
            f_probe1.result(timeout=10)
            f_probe2.result(timeout=10)

        with SessionFactory() as db:
            finished_export = db.get(OrderReportExport, export_job_id)
            export_state = finished_export.state if finished_export else "missing"
            export_bytes = finished_export.csv_size or 0 if finished_export else 0

        # 3. Seed expired cleanup buckets and measure pruning lag across bounded batches
        old_cutoff = datetime.now(timezone.utc) - timedelta(days=5)
        attempt_keys = [f"bench-att-{token}-{i:05d}".ljust(64, "0")[:64] for i in range(cleanup_rows)]
        abandoned_keys = [f"bench-ab-{token}-{i:04d}"[:64] for i in range(cleanup_rows)]
        with SessionFactory() as db:
            db.add_all([OrderAccessAttempt(key_hash=k, window_started_at=old_cutoff, attempts=1) for k in attempt_keys])
            db.add_all([
                AbandonedCheckoutAttempt(key=k, session_hash=f"sess-{token}".ljust(64, "0")[:64], expires_at=old_cutoff)
                for k in abandoned_keys
            ])
            db.commit()

        cleanup_batches = 0
        t_clean0 = time.monotonic()
        with SessionFactory() as db:
            while True:
                remaining_before = int(
                    db.scalar(select(func.count()).where(OrderAccessAttempt.key_hash.in_(attempt_keys))) or 0
                ) + int(
                    db.scalar(select(func.count()).where(AbandonedCheckoutAttempt.key.in_(abandoned_keys))) or 0
                )
                if remaining_before == 0:
                    break
                prune_order_access(db, datetime.now(timezone.utc), batch_size=250)
                prune_checkout_abandonments(db, batch_size=250)
                db.commit()
                cleanup_batches += 1
        cleanup_ms = (time.monotonic() - t_clean0) * 1000.0

        return {
            "checkout_burst": {
                "workers": checkout_workers,
                "ordered": ordered_count,
                "conflicts": conflict_count,
                "latency": _percentiles_ms(checkout_latencies),
            },
            "export_pipeline": {
                "seeded_orders": export_orders,
                "worker_ran": ran,
                "state": export_state,
                "gzip_bytes": export_bytes,
                "export_duration_ms": round(export_ms, 2),
                "concurrent_readiness_probes": _percentiles_ms(probe_latencies),
            },
            "cleanup_lag": {
                "seeded_rows": cleanup_rows * 2,
                "batches": cleanup_batches,
                "duration_ms": round(cleanup_ms, 2),
            },
            "runtime_telemetry": get_runtime_telemetry(),
        }
    finally:
        with SessionFactory() as cleanup_db:
            cleanup_db.execute(delete(OrderReportExport).where(OrderReportExport.owner_id == owner_id))
            if attempt_keys:
                cleanup_db.execute(delete(OrderAccessAttempt).where(OrderAccessAttempt.key_hash.in_(attempt_keys)))
            if abandoned_keys:
                cleanup_db.execute(delete(AbandonedCheckoutAttempt).where(AbandonedCheckoutAttempt.key.in_(abandoned_keys)))
            if created_order_ids:
                cleanup_db.execute(
                    text("DELETE FROM stock_reservations WHERE order_line_id IN (SELECT id FROM order_lines WHERE order_id = ANY(:oids))"),
                    {"oids": created_order_ids},
                )
                cleanup_db.execute(text("DELETE FROM order_lines WHERE order_id = ANY(:oids)"), {"oids": created_order_ids})
                cleanup_db.execute(text("DELETE FROM orders WHERE id = ANY(:oids)"), {"oids": created_order_ids})
            if sv_id is not None:
                cleanup_db.execute(text("DELETE FROM stock_events WHERE supplier_variant_id = :svid"), {"svid": sv_id})
                cleanup_db.execute(text("DELETE FROM inventory_balances WHERE supplier_variant_id = :svid"), {"svid": sv_id})
                cleanup_db.execute(text("DELETE FROM supplier_variants WHERE id = :svid"), {"svid": sv_id})
            if var_id is not None:
                cleanup_db.execute(text("DELETE FROM variants WHERE id = :vid"), {"vid": var_id})
            cleanup_db.execute(text("DELETE FROM products WHERE id = :pid"), {"pid": prod_id})
            cleanup_db.execute(text("DELETE FROM collections WHERE id = :cid"), {"cid": col_id})
            cleanup_db.execute(text("DELETE FROM suppliers WHERE id = :sid"), {"sid": sup_id})
            cleanup_db.execute(text("DELETE FROM user_accounts WHERE id = :oid"), {"oid": owner_id})
            cleanup_db.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--export-orders", type=int, default=500)
    parser.add_argument("--cleanup-rows", type=int, default=500)
    args = parser.parse_args()

    validate_benchmark_url(settings.database_url)
    engine = create_engine(settings.database_url, pool_size=max(8, args.workers + 2), max_overflow=4, pool_pre_ping=True)
    try:
        results = run_capacity_baseline(
            engine,
            checkout_workers=args.workers,
            export_orders=args.export_orders,
            cleanup_rows=args.cleanup_rows,
        )
        print(json.dumps(results, indent=2, sort_keys=True))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

