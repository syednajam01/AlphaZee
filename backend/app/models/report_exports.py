"""Private, short-lived order economics CSV jobs."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class OrderReportExport(Base):
    __tablename__ = 'order_report_exports'
    __table_args__ = (
        CheckConstraint("state IN ('queued', 'running', 'ready', 'failed')", name='ck_order_report_export_state'),
        Index('ix_order_report_exports_owner_created', 'owner_id', 'created_at', 'id'),
        Index('ix_order_report_exports_waiting', 'available_at', 'id',
              postgresql_where=text("state IN ('queued', 'running')")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey('user_accounts.id', ondelete='CASCADE'))
    filters: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(12), default='queued')
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    lease_id: Mapped[UUID | None]
    snapshot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(24))
    csv_gzip: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    csv_size: Mapped[int | None]
