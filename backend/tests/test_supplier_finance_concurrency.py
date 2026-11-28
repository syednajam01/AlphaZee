"""Real independent PostgreSQL transactions; never the application database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
import uuid
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.models.suppliers import Supplier
from app.models.supplier_finance import SupplierLedgerEntry, SupplierPaymentAllocation
from app.schemas.supplier_finance import (
    AllocatePaymentRequest, SupplierAdvanceRequest, SupplierPaymentRequest, SupplierRefundRequest,
)
from app.services.supplier_finance import (
    allocate_payment_advance, post_supplier_advance, post_supplier_payment, post_supplier_refund, reverse_ledger_entry,
)


@pytest.fixture
def ledger(test_engine):
    with Session(test_engine, autoflush=False) as db:
        supplier = Supplier(name='SAMPLE concurrency', slug=f'concurrency-{uuid.uuid4().hex}', status='active')
        db.add(supplier); db.flush()
        supplier_id = supplier.id
        charge = SupplierLedgerEntry(supplier_id=supplier_id, entry_type='charge', direction='credit',
            amount_minor=10000, reference='SAMPLE charge', effective_date=date.today(), status='posted')
        payments = [SupplierLedgerEntry(supplier_id=supplier_id, entry_type='advance', direction='debit',
            amount_minor=10000, reference=f'SAMPLE advance {i}', effective_date=date.today(), status='posted') for i in range(2)]
        db.add_all([charge, *payments]); db.commit()
        ids = (charge.id, [p.id for p in payments])
    try:
        yield supplier_id, *ids
    finally:
        with Session(test_engine) as db:
            entry_ids = select(SupplierLedgerEntry.id).where(SupplierLedgerEntry.supplier_id == supplier_id)
            db.execute(delete(SupplierPaymentAllocation).where(SupplierPaymentAllocation.payment_entry_id.in_(entry_ids)))
            db.execute(delete(SupplierLedgerEntry).where(SupplierLedgerEntry.supplier_id == supplier_id))
            db.execute(delete(Supplier).where(Supplier.id == supplier_id)); db.commit()


def test_two_allocations_cannot_overpay_one_charge(test_engine, ledger):
    supplier, charge, payments = ledger
    barrier = Barrier(2)
    def allocate(payment):
        with Session(test_engine, autoflush=False) as db:
            barrier.wait(timeout=10)
            try:
                allocate_payment_advance(db, supplier, payment, AllocatePaymentRequest(
                    charge_entry_id=charge, amount_minor=7000))
                return 'allocated'
            except HTTPException:
                db.rollback(); return 'rejected'
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(allocate, payments))
    assert sorted(outcomes) == ['allocated', 'rejected']
    with Session(test_engine) as db:
        assert db.scalar(select(func.sum(SupplierPaymentAllocation.allocated_amount_minor)).where(
            SupplierPaymentAllocation.charge_entry_id == charge)) == 7000


def test_concurrent_same_payment_key_posts_once(test_engine, ledger):
    supplier = ledger[0]
    barrier = Barrier(2)
    key = f'pay_{uuid.uuid4().hex}'
    def pay(_):
        with Session(test_engine, autoflush=False) as db:
            barrier.wait(timeout=10)
            entry, _ = post_supplier_payment(db, supplier, SupplierPaymentRequest(
                amount_minor=5000, reference='SAMPLE repeated payment', effective_date=date.today(),
                payment_method='bank_transfer', idempotency_key=key))
            return entry.id
    with ThreadPoolExecutor(max_workers=2) as workers:
        ids = list(workers.map(pay, range(2)))
    assert ids[0] == ids[1]
    with Session(test_engine) as db:
        assert db.scalar(select(func.count(SupplierLedgerEntry.id)).where(
            SupplierLedgerEntry.supplier_id == supplier, SupplierLedgerEntry.entry_type == 'payment')) == 1


@pytest.mark.parametrize('commands', [('payment', 'advance'), ('refund', 'refund')])
def test_concurrent_distinct_keys_share_cash_reference(test_engine, ledger, commands):
    supplier = ledger[0]
    barrier = Barrier(2)

    def post(index):
        with Session(test_engine, autoflush=False) as db:
            payload = dict(amount_minor=5000, effective_date=date.today(),
                           reference=('SAMPLE reference-7' if index else '\t sample REFERENCE-7 \n'),
                           idempotency_key=f'sample-{uuid.uuid4().hex}')
            barrier.wait(timeout=10)
            try:
                if commands[index] == 'payment':
                    post_supplier_payment(db, supplier, SupplierPaymentRequest(**payload, payment_method='bank_transfer'))
                elif commands[index] == 'advance':
                    post_supplier_advance(db, supplier, SupplierAdvanceRequest(**payload, payment_method='bank_transfer'))
                else:
                    post_supplier_refund(db, supplier, SupplierRefundRequest(**payload, refund_method='bank_transfer'))
                return 'recorded'
            except HTTPException as error:
                assert error.status_code == 409 and 'already posted' in error.detail
                return 'duplicate'

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(post, range(2))) == ['duplicate', 'recorded']
    with Session(test_engine) as db:
        assert db.scalar(select(func.sum(SupplierLedgerEntry.amount_minor)).where(
            SupplierLedgerEntry.supplier_id == supplier, SupplierLedgerEntry.amount_minor == 5000)) == 5000


def test_cash_reference_scope_database_constraint_and_correction(ledger, db_session):
    supplier = ledger[0]
    reference = 'SAMPLE-' + 'A' * 113
    data = dict(amount_minor=5000, reference=reference, effective_date=date.today())
    first = post_supplier_advance(db_session, supplier, SupplierAdvanceRequest(
        **data, payment_method='bank_transfer', idempotency_key='first'))
    incoming = post_supplier_refund(db_session, supplier, SupplierRefundRequest(
        **data, refund_method='bank_transfer', idempotency_key='incoming'))
    assert first.id != incoming.id
    other = Supplier(name='SAMPLE separate supplier', slug=f'other-{uuid.uuid4().hex}', status='active')
    db_session.add(other)
    db_session.flush()
    another_supplier = post_supplier_advance(db_session, other.id, SupplierAdvanceRequest(
        **data, payment_method='bank_transfer', idempotency_key='first'))
    assert another_supplier.supplier_id != first.supplier_id

    with pytest.raises(IntegrityError) as caught, db_session.begin_nested():
        db_session.add(SupplierLedgerEntry(supplier_id=supplier, entry_type='payment',
            direction='debit', status='posted', **data))
        db_session.flush()
    assert caught.value.orig.diag.constraint_name == 'uq_supplier_ledger_cash_reference'
    reverse_ledger_entry(db_session, first.id, 'SAMPLE correction')
    corrected = post_supplier_advance(db_session, supplier, SupplierAdvanceRequest(
        **{**data, 'amount_minor': 4000}, payment_method='bank_transfer', idempotency_key='correction'))
    assert corrected.id != first.id
    assert corrected.reference == reference


def test_historical_cash_reference_stays_blocked_while_another_entry_is_posted(ledger, db_session):
    supplier = ledger[0]
    data = dict(amount_minor=5000, reference='SAMPLE legacy reference', effective_date=date.today())
    active = post_supplier_advance(db_session, supplier, SupplierAdvanceRequest(
        **data, payment_method='bank_transfer', idempotency_key='original'))
    historical = SupplierLedgerEntry(supplier_id=supplier, entry_type='payment',
        direction='debit', status='posted', legacy_duplicate_reference=True, **data)
    db_session.add(historical)
    db_session.flush()
    reverse_ledger_entry(db_session, active.id, 'SAMPLE correction')
    with pytest.raises(HTTPException) as caught:
        post_supplier_advance(db_session, supplier, SupplierAdvanceRequest(
            **data, payment_method='bank_transfer', idempotency_key='duplicate'))
    assert caught.value.status_code == 409
    reverse_ledger_entry(db_session, historical.id, 'SAMPLE reconciliation correction')
    replacement = post_supplier_advance(db_session, supplier, SupplierAdvanceRequest(
        **data, payment_method='bank_transfer', idempotency_key='replacement'))
    assert replacement.id != historical.id
