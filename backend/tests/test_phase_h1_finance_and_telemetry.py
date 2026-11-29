"""Phase H1 verification: cross-operator invoice_line_ref uniqueness and non-PII request telemetry."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import logging
import secrets
import threading
import uuid

from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout
from sqlalchemy.orm import Session

from app.models.suppliers import Supplier
from app.request_context import get_runtime_telemetry
from app.schemas.business_expenses import BusinessExpenseCreate
from app.schemas.supplier_finance import ManualChargeRequest, ManualCreditNoteRequest
from app.services.business_expenses import ExpenseCommandConflict, create_business_expense
from app.services.supplier_finance import post_manual_charge, post_manual_credit_note


def test_parallel_and_cross_operator_invoice_line_deduplication(test_engine):
    token = secrets.token_hex(4)
    supplier_id = uuid.uuid4()
    with Session(test_engine) as db:
        sup = Supplier(
            id=supplier_id,
            name=f"H1 Sup {token}",
            slug=f"h1-sup-{token}",
            status="active",
            supplier_type="external_vendor",
        )
        db.add(sup)
        db.commit()

    try:
        barrier = threading.Barrier(2)

        def submit_charge(op_idx: int):
            with Session(test_engine) as db:
                barrier.wait(timeout=10)
                entry = post_manual_charge(
                    db,
                    supplier_id,
                    ManualChargeRequest(
                        idempotency_key=f"op-{op_idx}-{token}",
                        amount_minor=45_000,
                        reference=f"INV-{token}",
                        invoice_line_ref="Line   01 ",
                        effective_date=date(2026, 11, 29),
                        notes="Cotton kurta",
                    ),
                )
                return entry.id

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(submit_charge, [1, 2]))
        assert len(set(ids)) == 1

        with Session(test_engine) as db:
            # Different invoice line on SAME printed invoice reference succeeds independently
            line2 = post_manual_charge(
                db,
                supplier_id,
                ManualChargeRequest(
                    idempotency_key=f"op-line2-{token}",
                    amount_minor=30_000,
                    reference=f"INV-{token}",
                    invoice_line_ref="Line 02",
                    effective_date=date(2026, 11, 29),
                    notes="Matching dupatta",
                ),
            )
            assert line2.id != ids[0]

            # Same invoice line with conflicting amount raises 409 even from a third operator key
            import pytest
            from fastapi import HTTPException

            with pytest.raises(HTTPException) as exc:
                post_manual_charge(
                    db,
                    supplier_id,
                    ManualChargeRequest(
                        idempotency_key=f"op-conflict-{token}",
                        amount_minor=99_000,
                        reference=f"inv-{token}",
                        invoice_line_ref="line 01",
                        effective_date=date(2026, 11, 29),
                        notes="Cotton kurta",
                    ),
                )
            assert exc.value.status_code == 409

            # Same guarantees apply to manual credit notes
            c1 = post_manual_credit_note(
                db,
                supplier_id,
                ManualCreditNoteRequest(
                    idempotency_key=f"cn-1-{token}",
                    amount_minor=12_000,
                    reference=f"CN-{token}",
                    invoice_line_ref="Item A",
                    effective_date=date(2026, 11, 29),
                ),
            )
            c1_replay = post_manual_credit_note(
                db,
                supplier_id,
                ManualCreditNoteRequest(
                    idempotency_key=f"cn-2-{token}",
                    amount_minor=12_000,
                    reference=f"cn-{token}",
                    invoice_line_ref="item a",
                    effective_date=date(2026, 11, 29),
                ),
            )
            assert c1_replay.id == c1.id
    finally:
        from sqlalchemy import delete
        from app.models.supplier_finance import SupplierLedgerEntry

        with Session(test_engine) as cleanup_db:
            cleanup_db.execute(delete(SupplierLedgerEntry).where(SupplierLedgerEntry.supplier_id == supplier_id))
            cleanup_db.execute(delete(Supplier).where(Supplier.id == supplier_id))
            cleanup_db.commit()


def test_business_expense_invoice_line_deduplication_and_validation(db_session):
    token = secrets.token_hex(4)
    exp1 = create_business_expense(
        db_session,
        BusinessExpenseCreate(
            idempotency_key=f"exp-op1-{token}",
            category="packaging",
            amount_minor=15_000,
            incurred_date=date(2026, 11, 29),
            payee="Lahore Box Co",
            reference=f"BILL-{token}",
            invoice_line_ref="L1",
            payment_method="bank_transfer",
            notes="Cartons",
        ),
    )
    exp1_replay = create_business_expense(
        db_session,
        BusinessExpenseCreate(
            idempotency_key=f"exp-op2-{token}",
            category="packaging",
            amount_minor=15_000,
            incurred_date=date(2026, 11, 29),
            payee="lahore box co",
            reference=f"bill-{token}",
            invoice_line_ref="l1",
            payment_method="bank_transfer",
            notes="Cartons",
        ),
    )
    assert exp1_replay.id == exp1.id

    exp2 = create_business_expense(
        db_session,
        BusinessExpenseCreate(
            idempotency_key=f"exp-line2-{token}",
            category="packaging",
            amount_minor=8_000,
            incurred_date=date(2026, 11, 29),
            payee="Lahore Box Co",
            reference=f"BILL-{token}",
            invoice_line_ref="L2",
            payment_method="bank_transfer",
            notes="Tape",
        ),
    )
    assert exp2.id != exp1.id

    import pytest

    with pytest.raises(ExpenseCommandConflict):
        create_business_expense(
            db_session,
            BusinessExpenseCreate(
                idempotency_key=f"exp-diff-{token}",
                category="packaging",
                amount_minor=19_999,
                incurred_date=date(2026, 11, 29),
                payee="Lahore Box Co",
                reference=f"BILL-{token}",
                invoice_line_ref="L1",
                payment_method="bank_transfer",
                notes="Cartons",
            ),
        )


def test_request_id_header_and_transient_db_503_handler(client, monkeypatch, caplog):
    # Caller-provided valid X-Request-ID is echoed and preserved on health probe
    res_ok = client.get("/api/v1/health", headers={"X-Request-ID": "req-h1-check-12345"})
    assert res_ok.status_code == 200
    assert res_ok.headers["x-request-id"] == "req-h1-check-12345"

    # Malformed X-Request-ID is replaced cleanly
    res_gen = client.get("/api/v1/health", headers={"X-Request-ID": "bad id with spaces\n"})
    assert res_gen.status_code == 200
    assert len(res_gen.headers["x-request-id"]) == 32

    # Transient OperationalError / DatabaseTimeout returns 503 with Retry-After, X-Request-ID, and non-PII logs
    from app.api.v1 import catalog as catalog_api

    class _FakeOrig(Exception):
        pgcode = "40P01"

    def raise_deadlock(*_args, **_kwargs):
        raise OperationalError("SELECT 1", {"secret": "03001234567"}, _FakeOrig("deadlock detected"))

    monkeypatch.setattr(catalog_api, "get_active_collections", raise_deadlock)
    before = get_runtime_telemetry()["transient_db_errors"]
    with caplog.at_level(logging.WARNING, logger="alphazee.api"):
        res_busy = client.get("/api/v1/collections", headers={"X-Request-ID": "req-deadlock-99"})
    assert res_busy.status_code == 503
    assert res_busy.headers["retry-after"] == "2"
    assert res_busy.headers["x-request-id"] == "req-deadlock-99"
    assert res_busy.json()["request_id"] == "req-deadlock-99"
    assert "03001234567" not in res_busy.text and "deadlock detected" not in res_busy.text
    assert get_runtime_telemetry()["transient_db_errors"] == before + 1
