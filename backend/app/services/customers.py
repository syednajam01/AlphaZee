"""Service layer for automatic customer profile sync and Admin Customers directory."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.customers import Customer
from app.models.orders import Order
from app.schemas.customers import (
    AdminCustomerDetailResponse,
    AdminCustomerKpiSummarySchema,
    AdminCustomerListResponse,
    AdminCustomerOrderBriefSchema,
    AdminCustomerSummarySchema,
    AdminCustomerUpdateRequest,
)
from app.services.shipping import is_karachi_city


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def upsert_customer_from_order(
    db: Session,
    *,
    phone: str,
    full_name: str,
    email: str | None,
    address_line1: str,
    address_line2: str | None,
    city: str,
    province: str,
    postal_code: str | None,
    placed_at: datetime,
) -> uuid.UUID:
    """Create or update a Customer profile keyed by normalized Pakistan phone and return its UUID."""
    now = _utcnow()
    clean_email = email.strip() if email and email.strip() else None
    clean_addr2 = address_line2.strip() if address_line2 and address_line2.strip() else None
    clean_postal = postal_code.strip() if postal_code and postal_code.strip() else None

    stmt = (
        pg_insert(Customer)
        .values(
            phone=phone,
            full_name=full_name.strip(),
            email=clean_email,
            last_address_line1=address_line1.strip(),
            last_address_line2=clean_addr2,
            city=city.strip(),
            province=province.strip(),
            postal_code=clean_postal,
            first_order_at=placed_at,
            last_order_at=placed_at,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[Customer.phone],
            set_={
                "full_name": full_name.strip(),
                "email": func.coalesce(clean_email, Customer.email),
                "last_address_line1": address_line1.strip(),
                "last_address_line2": clean_addr2,
                "city": city.strip(),
                "province": province.strip(),
                "postal_code": clean_postal,
                "first_order_at": func.coalesce(Customer.first_order_at, placed_at),
                "last_order_at": func.greatest(func.coalesce(Customer.last_order_at, placed_at), placed_at),
                "updated_at": now,
            },
        )
        .returning(Customer.id)
    )
    customer_id = db.execute(stmt).scalar_one()
    return customer_id


def _order_stats_subquery():
    return (
        select(
            Order.customer_id.label("customer_id"),
            func.count(Order.id).label("order_count"),
            func.coalesce(
                func.sum(case((Order.order_status == "delivered", 1), else_=0)),
                0,
            ).label("delivered_count"),
            func.coalesce(
                func.sum(case((Order.order_status == "rto", 1), else_=0)),
                0,
            ).label("rto_count"),
            func.coalesce(
                func.sum(case((Order.order_status == "cancelled", 1), else_=0)),
                0,
            ).label("cancelled_count"),
            func.coalesce(
                func.sum(
                    case(
                        (Order.order_status.notin_(["cancelled", "rto"]), Order.total_minor),
                        else_=0,
                    )
                ),
                0,
            ).label("total_spent_minor"),
        )
        .where(Order.customer_id.is_not(None))
        .group_by(Order.customer_id)
        .subquery()
    )


def _city_zone_for(city: str | None) -> str:
    return "karachi" if is_karachi_city(city) else "other_cities"


def _row_to_summary(customer: Customer, stats_row) -> AdminCustomerSummarySchema:
    return AdminCustomerSummarySchema(
        id=customer.id,
        phone=customer.phone,
        full_name=customer.full_name,
        email=customer.email,
        city=customer.city,
        province=customer.province,
        city_zone=_city_zone_for(customer.city),
        risk_flag=customer.risk_flag,
        admin_notes=customer.admin_notes,
        order_count=int(stats_row.order_count or 0) if stats_row is not None else 0,
        delivered_count=int(stats_row.delivered_count or 0) if stats_row is not None else 0,
        rto_count=int(stats_row.rto_count or 0) if stats_row is not None else 0,
        cancelled_count=int(stats_row.cancelled_count or 0) if stats_row is not None else 0,
        total_spent_minor=int(stats_row.total_spent_minor or 0) if stats_row is not None else 0,
        first_order_at=customer.first_order_at,
        last_order_at=customer.last_order_at,
    )


def list_customers(
    db: Session,
    *,
    search: str | None = None,
    city_zone: str | None = None,
    risk_flag: str | None = None,
    repeat_only: bool = False,
    page: int = 1,
    page_size: int = 25,
) -> AdminCustomerListResponse:
    stats_sq = _order_stats_subquery()

    # Compute KPI strip across all customers
    all_rows = db.execute(
        select(
            Customer.city,
            Customer.risk_flag,
            func.coalesce(stats_sq.c.order_count, 0).label("order_count"),
        ).outerjoin(stats_sq, stats_sq.c.customer_id == Customer.id)
    ).all()

    kpis = AdminCustomerKpiSummarySchema(
        total_customers=len(all_rows),
        repeat_customers=sum(1 for r in all_rows if int(r.order_count or 0) >= 2),
        karachi_customers=sum(1 for r in all_rows if is_karachi_city(r.city)),
        other_city_customers=sum(1 for r in all_rows if not is_karachi_city(r.city)),
        vip_customers=sum(1 for r in all_rows if r.risk_flag == "vip"),
        watchlist_customers=sum(1 for r in all_rows if r.risk_flag == "watchlist"),
    )

    stmt = (
        select(
            Customer,
            func.coalesce(stats_sq.c.order_count, 0).label("order_count"),
            func.coalesce(stats_sq.c.delivered_count, 0).label("delivered_count"),
            func.coalesce(stats_sq.c.rto_count, 0).label("rto_count"),
            func.coalesce(stats_sq.c.cancelled_count, 0).label("cancelled_count"),
            func.coalesce(stats_sq.c.total_spent_minor, 0).label("total_spent_minor"),
        )
        .outerjoin(stats_sq, stats_sq.c.customer_id == Customer.id)
        .order_by(Customer.last_order_at.desc().nullslast(), Customer.created_at.desc())
    )

    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Customer.full_name.ilike(q),
                Customer.phone.ilike(q),
                Customer.email.ilike(q),
                Customer.city.ilike(q),
            )
        )

    if risk_flag in {"normal", "vip", "watchlist"}:
        stmt = stmt.where(Customer.risk_flag == risk_flag)

    if repeat_only:
        stmt = stmt.where(func.coalesce(stats_sq.c.order_count, 0) >= 2)

    rows = db.execute(stmt).all()

    if city_zone in {"karachi", "other_cities"}:
        rows = [
            r for r in rows
            if _city_zone_for(r[0].city) == city_zone
        ]

    total = len(rows)
    start = max(0, (page - 1) * page_size)
    page_rows = rows[start : start + page_size]

    items = [_row_to_summary(r[0], r) for r in page_rows]
    return AdminCustomerListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        kpis=kpis,
    )


def get_customer_detail(db: Session, customer_id: uuid.UUID) -> AdminCustomerDetailResponse | None:
    stats_sq = _order_stats_subquery()
    row = db.execute(
        select(
            Customer,
            func.coalesce(stats_sq.c.order_count, 0).label("order_count"),
            func.coalesce(stats_sq.c.delivered_count, 0).label("delivered_count"),
            func.coalesce(stats_sq.c.rto_count, 0).label("rto_count"),
            func.coalesce(stats_sq.c.cancelled_count, 0).label("cancelled_count"),
            func.coalesce(stats_sq.c.total_spent_minor, 0).label("total_spent_minor"),
        )
        .outerjoin(stats_sq, stats_sq.c.customer_id == Customer.id)
        .where(Customer.id == customer_id)
    ).first()

    if row is None:
        return None

    customer: Customer = row[0]
    orders = db.scalars(
        select(Order)
        .where(Order.customer_id == customer.id)
        .order_by(Order.placed_at.desc(), Order.id.desc())
    ).all()

    summary = _row_to_summary(customer, row)
    return AdminCustomerDetailResponse(
        **summary.model_dump(),
        last_address_line1=customer.last_address_line1,
        last_address_line2=customer.last_address_line2,
        postal_code=customer.postal_code,
        orders=[
            AdminCustomerOrderBriefSchema(
                id=o.id,
                order_number=o.order_number,
                placed_at=o.placed_at,
                total_minor=o.total_minor,
                shipping_fee_minor=o.shipping_fee_minor,
                payment_method=o.payment_method,
                payment_status=o.payment_status,
                order_status=o.order_status,
                shipping_city=o.shipping_city,
                shipping_province=o.shipping_province,
                shipping_address_line1=o.shipping_address_line1,
            )
            for o in orders
        ],
    )


def update_customer(
    db: Session,
    customer_id: uuid.UUID,
    payload: AdminCustomerUpdateRequest,
) -> AdminCustomerDetailResponse | None:
    customer = db.get(Customer, customer_id)
    if customer is None:
        return None

    data = payload.model_dump(exclude_unset=True)
    if "risk_flag" in data and data["risk_flag"] is not None:
        customer.risk_flag = data["risk_flag"]
    if "admin_notes" in data:
        notes = data["admin_notes"]
        customer.admin_notes = notes.strip() if notes and notes.strip() else None
    customer.updated_at = _utcnow()
    db.flush()
    return get_customer_detail(db, customer_id)
