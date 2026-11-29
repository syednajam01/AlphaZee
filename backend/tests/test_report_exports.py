"""Exercise queued CSV publication and recovery with isolated PostgreSQL."""
import csv
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
import gzip
import io
from time import perf_counter
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models.orders import Order
from app.models.report_exports import OrderReportExport
from app.models.supplier_finance import SupplierLedgerEntry, SupplierPaymentAllocation
from app.models.suppliers import Supplier, UserAccount
from app.services import financial_report, report_exports


REPORTS = '/api/v1/admin/reports/orders/exports'


@pytest.fixture
def export_store(test_engine):
    factory = sessionmaker(bind=test_engine, expire_on_commit=False, autoflush=False)
    owner_id = uuid4()
    with factory.begin() as db:
        db.add(UserAccount(id=owner_id, auth_subject=f'test-export:{owner_id}', display_name='SAMPLE Export Owner'))
    try:
        yield factory, owner_id
    finally:
        with factory.begin() as db:
            db.execute(delete(UserAccount).where(UserAccount.id == owner_id))


def test_exports_require_owner_csrf_and_only_reveal_the_owners_jobs(admin_client, db_session, monkeypatch):
    # Enable API submission after the test client starts. The worker uses an isolated factory separately.
    monkeypatch.setattr(settings, 'report_export_worker_enabled', True)
    assert admin_client.get(REPORTS, headers={'Cookie': ''}).status_code == 401
    assert admin_client.post(REPORTS, json={}, headers={'X-CSRF-Token': 'invalid'}).status_code == 403
    assert admin_client.post(REPORTS, json={'start_date': '2026-11-02', 'end_date': '2026-11-01'}).status_code == 422
    created = admin_client.post(REPORTS, json={'search': ' SAMPLE '})
    assert created.status_code == 202
    assert created.headers['Cache-Control'] == 'no-store'
    job_id = created.json()['id']
    assert admin_client.post(REPORTS, json={'search': 'SAMPLE'}).json()['id'] == job_id
    assert admin_client.get(f'{REPORTS}/{job_id}/download').status_code == 409
    job = db_session.get(OrderReportExport, UUID(job_id))
    job.state = 'ready'
    job.snapshot_at = job.created_at
    job.csv_gzip = gzip.compress(b'Order Number\r\nSAMPLE\r\n')
    job.csv_size = len(b'Order Number\r\nSAMPLE\r\n')
    other = UserAccount(auth_subject='test-export:other', display_name='SAMPLE Other Owner')
    db_session.add(other)
    db_session.flush()
    foreign = report_exports.enqueue_order_export(db_session, other.id, {})
    db_session.commit()
    assert [item['id'] for item in admin_client.get(REPORTS).json()] == [job_id]
    assert admin_client.get(f'{REPORTS}/{foreign.id}/download').status_code == 404
    download = admin_client.get(f'{REPORTS}/{job_id}/download')
    assert download.content == b'Order Number\r\nSAMPLE\r\n'
    assert download.headers['Cache-Control'] == 'no-store'
    assert download.headers['Content-Disposition'].startswith('attachment;')
    assert admin_client.post(REPORTS, json={'search': 'one'}).status_code == 202
    assert admin_client.post(REPORTS, json={'search': 'two'}).status_code == 202
    assert admin_client.post(REPORTS, json={'search': 'three'}).status_code == 429


def test_large_export_keeps_one_snapshot_during_a_supplier_payment(test_engine, export_store, monkeypatch):
    factory, owner = export_store
    prefix = f'SAMPLE-QUEUE-{uuid4().hex[:8]}'
    row_count = 5100
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO orders (order_number, customer_name, customer_phone, shipping_address_line1,
                shipping_city, shipping_province, payment_method, subtotal_minor, total_minor, placed_at)
            SELECT :prefix || '-' || n, 'SAMPLE', '03001234567', 'SAMPLE Street',
                   'Lahore', 'Punjab', 'cod', 10000, 10000, TIMESTAMPTZ '2026-01-01 00:00:00+00'
            FROM generate_series(1, :count) AS n
        """), {'prefix': prefix, 'count': row_count})
        order_query = select(Order.id, Order.order_number).where(Order.order_number.startswith(prefix)).order_by(Order.id.desc())
        expected = list(db.execute(order_query))
        last = expected[-1]
        supplier = Supplier(name=prefix, slug=prefix.lower(), status='active')
        db.add(supplier)
        db.flush()
        supplier_id = supplier.id
        charge = SupplierLedgerEntry(supplier_id=supplier_id, order_id=last.id, entry_type='charge',
            amount_minor=5000, direction='credit', reference=prefix, effective_date=date(2026, 1, 1))
        payment = SupplierLedgerEntry(supplier_id=supplier_id, entry_type='payment',
            amount_minor=5000, direction='debit', reference=prefix, effective_date=date(2026, 1, 1))
        db.add_all([charge, payment])
        db.flush()
        charge_id, payment_id = charge.id, payment.id
        job_id = report_exports.enqueue_order_export(db, owner, {'search': prefix}).id

    original = financial_report._order_economics_rows
    wrote = False

    def interleave(db, orders, **options):
        nonlocal wrote
        if not wrote:
            wrote = True
            with factory.begin() as writer:
                writer.add(SupplierPaymentAllocation(payment_entry_id=payment_id, charge_entry_id=charge_id,
                                                     allocated_amount_minor=5000))
                writer.execute(update(Order).where(Order.id == last.id).values(payment_status='verified'))
        yield from original(db, orders, **options)

    statement_count = 0

    def count_statement(*_):
        nonlocal statement_count
        statement_count += 1

    monkeypatch.setattr(financial_report, '_order_economics_rows', interleave)
    try:
        event.listen(test_engine, 'before_cursor_execute', count_statement)
        try:
            started = perf_counter()
            assert report_exports.run_order_export_once(factory)
            print(f'Exported {row_count} rows in {perf_counter() - started:.2f}s using {statement_count} SQL calls')
        finally:
            event.remove(test_engine, 'before_cursor_execute', count_statement)
        assert statement_count < 250
        with factory() as db:
            job = db.get(OrderReportExport, job_id)
            assert job.state == 'ready' and job.snapshot_at is not None
            decoded = gzip.decompress(job.csv_gzip)
            assert len(decoded) == job.csv_size
            rows = list(csv.DictReader(io.StringIO(decoded.decode())))
            assert [row['Order Number'] for row in rows] == [row.order_number for row in expected]
            assert rows[-1]['Supplier Paid (PKR)'] == '0.00'
            assert rows[-1]['Payment Status'] == 'pending'
            assert db.get(Order, last.id).payment_status == 'verified'
    finally:
        with factory.begin() as db:
            db.execute(delete(SupplierLedgerEntry).where(SupplierLedgerEntry.supplier_id == supplier_id))
            db.execute(delete(Supplier).where(Supplier.id == supplier_id))
            db.execute(delete(Order).where(Order.order_number.startswith(prefix)))


def test_expired_worker_lease_is_reclaimed_and_prevents_stale_publication(export_store):
    factory, owner = export_store
    queued = Barrier(2)

    def submit():
        with factory.begin() as db:
            queued.wait(timeout=10)
            return report_exports.enqueue_order_export(db, owner, {}).id

    with ThreadPoolExecutor(max_workers=2) as workers:
        submissions = [workers.submit(submit) for _ in range(2)]
        job_id, duplicate = [submission.result(timeout=20) for submission in submissions]
    assert job_id == duplicate
    with ThreadPoolExecutor(max_workers=1) as worker:
        with factory.begin() as holder:
            first = report_exports.claim_order_export(holder)
            assert first.job_id == job_id

            def competing_claim():
                with factory.begin() as contender:
                    return report_exports.claim_order_export(contender)

            assert worker.submit(competing_claim).result(timeout=10) is None
    with factory.begin() as db:
        assert report_exports.claim_order_export(db) is None
        db.get(OrderReportExport, job_id).available_at = db.scalar(select(func.now())) - timedelta(seconds=1)
    with factory.begin() as db:
        reclaimed = report_exports.claim_order_export(db)
        assert reclaimed.attempts == 2 and reclaimed.lease_id != first.lease_id
    with factory.begin() as db:
        assert not report_exports.finish_order_export(db, first, state='ready')
        assert report_exports.finish_order_export(db, reclaimed, state='failed', failure='interrupted')


def test_oversized_export_does_not_publish_partial_csv(export_store, monkeypatch):
    factory, owner = export_store
    with factory.begin() as db:
        job_id = report_exports.enqueue_order_export(db, owner, {'search': 'SAMPLE absent'}).id
    monkeypatch.setattr(report_exports, 'MAX_EXPORT_BYTES', 1)
    assert report_exports.run_order_export_once(factory)
    with factory() as db:
        job = db.get(OrderReportExport, job_id)
        assert job.state == 'failed' and job.failure == 'narrow_filters'
        assert job.csv_gzip is None and job.filters == {}


def test_export_retries_after_postgresql_connection_loss(test_engine, export_store, monkeypatch):
    factory, owner = export_store
    with factory.begin() as db:
        job_id = report_exports.enqueue_order_export(db, owner, {'search': 'SAMPLE absent'}).id

    def disconnect(db, *_args, **_kwargs):
        pid = db.scalar(text('SELECT pg_backend_pid()'))
        with test_engine.connect() as control:
            assert control.scalar(text('SELECT pg_terminate_backend(:pid, 5000)'), {'pid': pid})
        db.execute(text('SELECT 1'))

    with monkeypatch.context() as inject:
        inject.setattr(report_exports, 'write_order_economics_csv', disconnect)
        assert report_exports.run_order_export_once(factory)
    with factory.begin() as db:
        job = db.get(OrderReportExport, job_id)
        assert job.state == 'queued' and job.attempts == 1
        assert job.csv_gzip is None
        job.available_at = job.created_at
    assert report_exports.run_order_export_once(factory)
    with factory() as db:
        job = db.get(OrderReportExport, job_id)
        assert job.state == 'ready' and job.attempts == 2
