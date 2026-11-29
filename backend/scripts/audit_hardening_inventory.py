"""Read-only inventory script for remaining backend hardening items (no mutations, no PII output)."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.inventory import InventoryBalance
from app.models.orders import Order, PaymentReceipt
from app.models.shipments import Shipment
from app.models.supplier_finance import SupplierLedgerEntry
from app.models.vendor_portal import VendorStockShortage


def collect_hardening_inventory(db: Session, *, stale_days: int = 3) -> dict:
    """Summarize historical/operational backlog items safely without exposing PII or tokens."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)

    receipt_urls = list(db.scalars(select(PaymentReceipt.receipt_image_url)))
    external_hosts: Counter[str] = Counter()
    private_receipts = 0
    external_receipts = 0
    for url in receipt_urls:
        if isinstance(url, str) and url.startswith("/api/v1/"):
            private_receipts += 1
        else:
            external_receipts += 1
            host = urlsplit(url or "").hostname or "<invalid>"
            external_hosts[host] += 1

    legacy_duplicate_entries = int(
        db.scalar(
            select(func.count()).where(SupplierLedgerEntry.legacy_duplicate_reference.is_(True))
        )
        or 0
    )
    legacy_duplicate_suppliers = int(
        db.scalar(
            select(func.count(func.distinct(SupplierLedgerEntry.supplier_id))).where(
                SupplierLedgerEntry.legacy_duplicate_reference.is_(True)
            )
        )
        or 0
    )

    discounted_shipping_orders = db.execute(
        select(Order.shipping_rule_snapshot, Order.shipping_fee_minor, Order.discount_amount_minor).where(
            Order.discount_amount_minor > 0,
            Order.shipping_fee_minor > 0,
        )
    ).all()
    unclassified_shipping_discounts = 0
    for snap, fee_minor, disc_minor in discounted_shipping_orders:
        val = snap.get("shipping_discount_minor") if isinstance(snap, dict) else None
        if type(val) is not int or not (0 <= val <= min(fee_minor, disc_minor)):
            unclassified_shipping_discounts += 1

    legacy_shipments_pending_review = int(
        db.scalar(
            select(func.count()).where(Shipment.stock_reconciliation_status == "legacy_review")
        )
        or 0
    )
    open_vendor_shortages = int(
        db.scalar(
            select(func.count()).where(VendorStockShortage.status == "open")
        )
        or 0
    )
    balances_pending_ownership_review = int(
        db.scalar(
            select(func.count()).where(InventoryBalance.ownership_review_required.is_(True))
        )
        or 0
    )

    stale_unconfirmed_bank_orders = int(
        db.scalar(
            select(func.count()).where(
                Order.order_status == "placed",
                Order.payment_method == "bank_transfer",
                Order.payment_status == "pending",
                Order.hold_released_at.is_(None),
                Order.placed_at < cutoff,
            )
        )
        or 0
    )
    stale_placed_cod_orders = int(
        db.scalar(
            select(func.count()).where(
                Order.order_status == "placed",
                Order.payment_method == "cod",
                Order.placed_at < cutoff,
            )
        )
        or 0
    )

    return {
        "receipts": {
            "private_evidence_count": private_receipts,
            "external_legacy_count": external_receipts,
            "external_host_counts": dict(sorted(external_hosts.items())),
        },
        "finance": {
            "legacy_duplicate_cash_entries": legacy_duplicate_entries,
            "legacy_duplicate_suppliers": legacy_duplicate_suppliers,
            "unclassified_shipping_discount_orders": unclassified_shipping_discounts,
        },
        "orders_and_stock": {
            "legacy_shipments_pending_review": legacy_shipments_pending_review,
            "open_vendor_shortages": open_vendor_shortages,
            "balances_pending_ownership_review": balances_pending_ownership_review,
            "stale_unconfirmed_bank_orders": stale_unconfirmed_bank_orders,
            "stale_placed_cod_orders": stale_placed_cod_orders,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stale-days", type=int, default=3, help="Threshold age in days for stale placed holds")
    args = parser.parse_args()
    with SessionLocal() as db:
        report = collect_hardening_inventory(db, stale_days=args.stale_days)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

