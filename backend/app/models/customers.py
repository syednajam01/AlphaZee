"""Customer directory model synced automatically from storefront orders."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.orders import Order


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


ALLOWED_CUSTOMER_RISK_FLAGS = {"normal", "vip", "watchlist"}


class Customer(Base):
    """Unified customer profile keyed by normalized Pakistan mobile phone (03XXXXXXXXX)."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            "risk_flag IN ('normal', 'vip', 'watchlist')",
            name="ck_customers_risk_flag",
        ),
        Index("ix_customers_phone", "phone", unique=True),
        Index("ix_customers_city", "city"),
        Index("ix_customers_risk_flag", "risk_flag"),
        Index("ix_customers_last_order_at", "last_order_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    phone: Mapped[str] = mapped_column(String(50), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)

    last_address_line1: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_address_line2: Mapped[str | None] = mapped_column(String(300), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    province: Mapped[str | None] = mapped_column(String(100), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)

    risk_flag: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="normal",
        server_default=text("'normal'"),
    )
    admin_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    first_order_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_order_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=text("now()"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default=text("now()"),
        nullable=False,
    )

    orders: Mapped[list["Order"]] = relationship(back_populates="customer")
