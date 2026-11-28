"""Real, separate-session PostgreSQL contention on one COD shipment."""
from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from app.models.finance import CourierSettlementEntry
from app.models.shipments import Shipment
from app.services.finance import FinanceError, record_settlement
from app.services.shipments import ShipmentError, reconcile_legacy_stock, update_shipment_status


@pytest.fixture
def delivered_cod_shipment(test_engine):
    number = f'AZ-SETTLEMENT-{uuid.uuid4().hex[:8]}'
    with test_engine.begin() as conn:
        order_id = conn.scalar(text('''INSERT INTO orders
            (order_number, customer_name, customer_phone, shipping_address_line1,
             shipping_city, shipping_province, payment_method, payment_status,
             subtotal_minor, total_minor, order_status)
            VALUES (:number, 'SAMPLE Settlement', '03001112222', 'SAMPLE Street',
                    'Lahore', 'Punjab', 'cod', 'verified', 100000, 100000, 'delivered')
            RETURNING id'''), {'number': number})
        shipment_id = conn.scalar(text('''INSERT INTO shipments
            (order_id, courier_code, tracking_number, status, cod_amount_minor,
             cod_remittance_status, delivered_at)
            VALUES (:order_id, 'manual', :number, 'delivered', 100000,
                    'pending_remittance', now()) RETURNING id'''),
            {'order_id': order_id, 'number': number})
    try:
        yield shipment_id, number
    finally:
        # Separate-session checks commit by design; remove only this fixture's rows.
        with test_engine.begin() as conn:
            conn.execute(text('DELETE FROM courier_settlement_entries WHERE shipment_id=:id'),
                         {'id': shipment_id})
            conn.execute(text('DELETE FROM shipments WHERE id=:id'), {'id': shipment_id})
            conn.execute(text('DELETE FROM orders WHERE id=:id'), {'id': order_id})


def test_simultaneous_partial_receipts_cannot_exceed_collected_cod(test_engine, delivered_cod_shipment):
    shipment_id, number = delivered_cod_shipment

    barrier = threading.Barrier(2)

    def worker(index: int):
        with Session(test_engine) as db:
            barrier.wait(timeout=10)
            try:
                record_settlement(db, shipment_id=shipment_id, amount_minor=70000,
                                  reference=f'SAMPLE-RACE-{number}-{index}', deductions=[])
                db.commit()
                return 'recorded'
            except FinanceError:
                db.rollback()
                return 'rejected'

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(worker, range(2)))
    assert sorted(outcomes) == ['recorded', 'rejected']
    with Session(test_engine) as db:
        entries = db.scalars(select(CourierSettlementEntry).where(
            CourierSettlementEntry.shipment_id == shipment_id)).all()
        shipment = db.get(Shipment, shipment_id)
        assert len(entries) == 1
        assert entries[0].amount_minor == 70000
        assert shipment.cod_remitted_amount_minor == 70000
        assert shipment.settlement_outstanding_minor == 30000
        assert shipment.cod_remittance_status == 'partial'


@pytest.mark.parametrize('operation', ['status', 'reconcile'])
def test_legacy_shipment_operations_wait_on_order_before_locking_shipment(
    test_engine, delivered_cod_shipment, operation,
):
    shipment_id, _ = delivered_cod_shipment
    with test_engine.begin() as connection:
        order_id = connection.scalar(text("UPDATE shipments SET stock_reconciliation_status='legacy_review' "
                                          'WHERE id=:id RETURNING order_id'), {'id': shipment_id})

    waiting_on_order = threading.Event()

    def worker():
        with Session(test_engine) as db:
            @event.listens_for(db.connection(), 'before_cursor_execute')
            def observe_order_lock(_conn, _cursor, statement, _params, _context, _many):
                if 'FROM orders' in statement and 'FOR UPDATE' in statement:
                    waiting_on_order.set()

            with pytest.raises(ShipmentError):
                if operation == 'reconcile':
                    reconcile_legacy_stock(db, shipment_id=shipment_id, decisions={},
                                           note='SAMPLE reconciliation', actor_user_id=None)
                else:
                    update_shipment_status(db, shipment_id=shipment_id, status='delivered')

    with ThreadPoolExecutor(max_workers=1) as pool:
        with test_engine.begin() as connection:
            connection.execute(text('SELECT id FROM orders WHERE id=:id FOR UPDATE'), {'id': order_id})
            future = pool.submit(worker)
            assert waiting_on_order.wait(timeout=10)
            # The competing transaction has reached the order lock. The shipment
            # must still be available to the transaction that holds the parent.
            assert connection.scalar(text('SELECT id FROM shipments WHERE id=:id FOR UPDATE NOWAIT'),
                                     {'id': shipment_id}) == shipment_id
        future.result(timeout=10)
