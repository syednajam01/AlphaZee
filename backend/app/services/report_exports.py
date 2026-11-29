"""Durable, owner-scoped order report export queue."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import gzip
import io
import logging
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.report_exports import OrderReportExport
from app.schemas.financial_report import OrderReportExportRequest
from app.services.command_fingerprint import lock_command_key
from app.services.financial_report import ReportExportTooLarge, write_order_economics_csv


MAX_EXPORT_ROWS = 25_000
MAX_EXPORT_BYTES = 8 * 1024**2
MAX_EXPORT_SECONDS = 90
MAX_ATTEMPTS = 3
EXPORT_RETENTION = timedelta(hours=24)
EXPORT_LEASE = timedelta(minutes=3)
logger = logging.getLogger(__name__)


class ExportQueueFull(ValueError):
    pass


class ExportTimeLimit(ValueError):
    pass


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    lease_id: UUID
    filters: dict
    attempts: int


class CsvArtifactWriter:
    def __init__(self, stream):
        self.stream = stream
        self.size = 0
        self.deadline = monotonic() + MAX_EXPORT_SECONDS

    def write(self, value: str) -> int:
        if monotonic() >= self.deadline:
            raise ExportTimeLimit()
        encoded = value.encode('utf-8')
        self.size += len(encoded)
        if self.size > MAX_EXPORT_BYTES:
            raise ReportExportTooLarge('The report exceeds the download limit.')
        self.stream.write(encoded)
        return len(value)


def enqueue_order_export(db: Session, owner_id: UUID, filters: dict) -> OrderReportExport:
    lock_command_key(db, f'order-export:{owner_id}')
    now = db.scalar(select(func.statement_timestamp()))
    recent = list_order_exports(db, owner_id)
    active = [job for job in recent if job.state in ('queued', 'running')]
    duplicate = next((job for job in active if job.filters == filters), None)
    if duplicate is not None:
        return duplicate
    if len(active) >= 2 or len(recent) >= 8:
        raise ExportQueueFull('The export limit has been reached. Wait for an active export or for an older export to expire.')
    job = OrderReportExport(owner_id=owner_id, filters=filters, created_at=now, available_at=now,
                            expires_at=now + EXPORT_RETENTION)
    db.add(job)
    db.flush()
    return job


def list_order_exports(db: Session, owner_id: UUID) -> list[OrderReportExport]:
    return list(db.scalars(select(OrderReportExport).where(OrderReportExport.owner_id == owner_id,
        OrderReportExport.expires_at > func.statement_timestamp())
        .order_by(OrderReportExport.created_at.desc(), OrderReportExport.id.desc()).limit(8)))


def claim_order_export(db: Session) -> Claim | None:
    # The lease is the global worker slot. Replicas share a short claim transaction lock.
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(1774085315, 2019863598)')):
        return None
    job = OrderReportExport
    now = db.scalar(select(func.statement_timestamp()))
    expired = (select(job.id).where(job.expires_at <= now).order_by(job.expires_at, job.id)
               .limit(24).with_for_update(skip_locked=True))
    db.execute(delete(job).where(job.id.in_(expired)))
    exhausted = (select(job.id).where(job.state == 'running', job.available_at <= now,
        job.attempts >= MAX_ATTEMPTS).order_by(job.available_at, job.id).limit(24)
        .with_for_update(skip_locked=True))
    db.execute(update(job).where(job.id.in_(exhausted)).values(
        state='failed', lease_id=None, filters={}, failure='interrupted'))
    if db.scalar(select(exists().where(job.state == 'running', job.available_at > now, job.expires_at > now))):
        return None
    candidate = db.scalar(select(job).where(job.state.in_(('queued', 'running')),
        job.available_at <= now, job.expires_at > now + EXPORT_LEASE, job.attempts < MAX_ATTEMPTS)
        .order_by(job.available_at, job.id).with_for_update(skip_locked=True).limit(1))
    if candidate is None:
        return None
    candidate.state = 'running'
    candidate.lease_id = uuid4()
    candidate.available_at = now + EXPORT_LEASE
    candidate.attempts += 1
    return Claim(candidate.id, candidate.lease_id, candidate.filters, candidate.attempts)


def finish_order_export(db: Session, claim: Claim, **changes) -> bool:
    job = OrderReportExport
    if changes['state'] in ('ready', 'failed'):
        changes['filters'] = {}
    return db.execute(update(job).where(job.id == claim.job_id, job.lease_id == claim.lease_id,
        job.state == 'running', job.available_at > func.statement_timestamp())
        .values(lease_id=None, **changes)).rowcount == 1


def _generate_export(db: Session, claim: Claim) -> tuple[datetime, bytes, int]:
    db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
    db.execute(text('SET TRANSACTION READ ONLY'))
    db.execute(text("SET LOCAL statement_timeout = '5s'"))
    snapshot_at = db.scalar(select(func.statement_timestamp()))
    filters = OrderReportExportRequest.model_validate(claim.filters)
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', compresslevel=3, mtime=0) as compressed:
        writer = CsvArtifactWriter(compressed)
        write_order_economics_csv(db, writer, limit=MAX_EXPORT_ROWS, **filters.model_dump())
    return snapshot_at, output.getvalue(), writer.size


def run_order_export_once(session_factory=SessionLocal) -> bool:
    with session_factory.begin() as db:
        claim = claim_order_export(db)
    if claim is None:
        return False
    try:
        with session_factory.begin() as db:
            snapshot_at, content, size = _generate_export(db, claim)
        changes = dict(state='ready', snapshot_at=snapshot_at, csv_gzip=content, csv_size=size, failure=None)
    except (ReportExportTooLarge, ExportTimeLimit):
        changes = dict(state='failed', failure='narrow_filters')
    except OperationalError:
        changes = dict(state='failed', failure='interrupted')
        if claim.attempts < MAX_ATTEMPTS:
            changes = dict(state='queued', available_at=func.statement_timestamp() + timedelta(seconds=15 * claim.attempts))
    except Exception as error:
        logger.warning('Order export failed (%s)', type(error).__name__)
        changes = dict(state='failed', failure='interrupted')
    with session_factory.begin() as db:
        finish_order_export(db, claim, **changes)
    return True
