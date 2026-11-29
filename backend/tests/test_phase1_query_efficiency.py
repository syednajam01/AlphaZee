"""Regression tests ensuring Phase 1 N+1 refactors stay O(1) in SQL query count."""
from datetime import date, datetime, timezone
import uuid

from sqlalchemy import event

from app.api.v1.admin import get_admin_overview, get_inventory_summary_endpoint, list_admin_orders
from app.api.v1.media import library as list_media_library
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, StockReservation, SupplierVariant
from app.models.media import MediaAsset, ProductMedia
from app.models.orders import Order, OrderLine
from app.models.supplier_finance import SupplierLedgerEntry
from app.models.suppliers import Supplier, UserAccount
from app.services.financial_report import get_period_financial_report
from app.services.supplier_finance import get_supplier_ledger_summary
from app.services.vendor_portal import get_vendor_stock_list


def _count_queries(engine, fn):
    count = 0

    def _before(conn, cursor, statement, parameters, context, executemany):
        nonlocal count
        count += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        return fn(), count
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def test_phase1_admin_vendor_and_finance_endpoints_use_constant_queries(db_session):
    baseline_skus = get_inventory_summary_endpoint(db=db_session).total_variants
    baseline_ov = get_admin_overview(db=db_session).total_skus
    baseline_orders = list_admin_orders(order_status=None, order_id=None, q=None, page=1, page_size=20, db=db_session).total
    baseline_media = list_media_library(db=db_session, page=1, page_size=20, q=None, kind=None)["total"]
    baseline_liab = get_period_financial_report(db_session)["cash_reconciliation"]["supplier_liabilities_outstanding_minor"]

    now = datetime.now(timezone.utc)
    user = UserAccount(auth_subject="perf_phase1_owner", display_name="Phase 1 Owner", is_active=True)
    sup = Supplier(
        name="Phase 1 Vendor",
        slug=f"phase1-vendor-{uuid.uuid4().hex[:6]}",
        status="active",
        supplier_type="external_vendor",
    )
    col = Collection(id="p1-col", slug="p1-col", name="P1 Col", is_active=True, display_order=0)
    db_session.add_all([user, sup, col])
    db_session.flush()

    assets = []
    for i in range(15):
        mid = uuid.uuid4().hex
        asset = MediaAsset(
            id=mid,
            storage_key=f"{mid}.jpg",
            original_name=f"img_{i}.jpg",
            kind="image",
            content_type="image/jpeg",
            byte_size=1024,
            checksum=f"chk{i:08x}",
            width=800,
            height=1000,
            state="ready",
            creator_id=user.id,
        )
        assets.append(asset)
    db_session.add_all(assets)
    db_session.flush()

    sv_list = []
    variants = []
    for p_i in range(10):
        pid = f"p1-prod-{p_i}"
        prod = Product(
            id=pid,
            slug=pid,
            title=f"Phase 1 Piece {p_i}",
            collection_id=col.id,
            is_active=True,
            status="published",
            stock_management_source="vendor_managed",
            vendor_id=sup.id,
        )
        db_session.add(prod)
        db_session.flush()
        db_session.add(
            ProductMedia(product_id=pid, asset_id=assets[p_i].id, role="primary", display_order=0, alt_text=pid)
        )
        for s_idx, sz in enumerate(("S", "M", "L")):
            v = Variant(
                sku=f"P1-{p_i}-{sz}",
                product_id=pid,
                size=sz,
                color="Sand",
                price_minor=250000,
                is_active=True,
                availability=AvailabilityStatus.AVAILABLE,
            )
            db_session.add(v)
            db_session.flush()
            sv = SupplierVariant(
                supplier_id=sup.id, variant_id=v.id, active=True, supplier_cost_minor=120000
            )
            db_session.add(sv)
            db_session.flush()
            db_session.add(InventoryBalance(supplier_variant_id=sv.id, on_hand=10, version=1, last_counted_at=now))
            variants.append(v)
            sv_list.append(sv)

    for o_i in range(15):
        ord_obj = Order(
            order_number=f"AZ-P1-{o_i:05d}",
            customer_name=f"Buyer {o_i}",
            customer_phone=f"+92300{1110000 + o_i:07d}",
            shipping_address_line1="Street 1",
            shipping_city="Lahore",
            shipping_province="Punjab",
            payment_method="cod",
            payment_status="pending",
            order_status="placed",
            subtotal_minor=250000,
            shipping_fee_minor=20000,
            total_minor=270000,
            placed_at=now,
            updated_at=now,
        )
        db_session.add(ord_obj)
        db_session.flush()
        ol = OrderLine(
            order_id=ord_obj.id,
            variant_id=variants[o_i % len(variants)].id,
            product_title_snapshot="Piece",
            variant_sku_snapshot="P1-0-S",
            unit_price_minor=250000,
            unit_cost_minor=120000,
            acquisition_cost_minor=120000,
            quantity=1,
            line_total_minor=250000,
        )
        db_session.add(ol)
        db_session.flush()
        db_session.add(
            StockReservation(
                supplier_variant_id=sv_list[o_i % len(sv_list)].id,
                order_line_id=ol.id,
                quantity=1,
                stage="held",
            )
        )

    db_session.add(
        SupplierLedgerEntry(
            supplier_id=sup.id,
            entry_type="charge",
            amount_minor=120000,
            direction="credit",
            reference="P1-CHG-1",
            effective_date=date.today(),
            status="posted",
            recorded_by_user_id=user.id,
        )
    )
    sup2 = Supplier(
        name="Phase 1 Vendor 2",
        slug=f"phase1-vendor2-{uuid.uuid4().hex[:6]}",
        status="active",
        supplier_type="external_vendor",
    )
    db_session.add(sup2)
    db_session.flush()
    db_session.add(
        SupplierLedgerEntry(
            supplier_id=sup2.id,
            entry_type="charge",
            amount_minor=50000,
            direction="credit",
            reference="P1-CHG-2",
            effective_date=date.today(),
            status="posted",
            recorded_by_user_id=user.id,
        )
    )
    db_session.flush()
    engine = db_session.get_bind()

    inv_res, inv_q = _count_queries(engine, lambda: get_inventory_summary_endpoint(db=db_session))
    assert inv_res.total_variants == baseline_skus + 30
    assert inv_q <= 6, f"Expected <=6 SQL queries for 30+ SKUs, got {inv_q}"

    ov_res, ov_q = _count_queries(engine, lambda: get_admin_overview(db=db_session))
    assert ov_res.total_skus == baseline_ov + 30
    assert ov_q <= 16, f"Expected <=16 SQL queries for overview, got {ov_q}"

    (v_items, v_total), v_q = _count_queries(engine, lambda: get_vendor_stock_list(db_session, sup.id, limit=50))
    assert v_total == 30 and len(v_items) == 30
    assert v_q <= 8, f"Expected <=8 SQL queries for 30 vendor SKUs, got {v_q}"

    ord_res, ord_q = _count_queries(engine, lambda: list_admin_orders(order_status=None, order_id=None, q=None, page=1, page_size=20, db=db_session))
    assert ord_res.total == baseline_orders + 15
    assert ord_q <= 10, f"Expected <=10 SQL queries for 15+ admin orders, got {ord_q}"

    med_res, med_q = _count_queries(engine, lambda: list_media_library(db=db_session, page=1, page_size=20, q=None, kind=None))
    assert med_res["total"] == baseline_media + 15
    assert med_q <= 8, f"Expected <=8 SQL queries for 15+ media assets, got {med_q}"

    pnl_res, pnl_q = _count_queries(engine, lambda: get_period_financial_report(db_session))
    assert pnl_res["cash_reconciliation"]["supplier_liabilities_outstanding_minor"] == baseline_liab + 170000
    assert pnl_q <= 36, f"Expected <=36 O(1) SQL queries for P&L across multiple suppliers, got {pnl_q}"

    sup_sum, sup_q = _count_queries(engine, lambda: get_supplier_ledger_summary(db_session, sup.id))
    assert sup_sum["outstanding_payable_minor"] == 120000
    assert sup_q <= 5, f"Expected <=5 SQL queries for supplier summary, got {sup_q}"

