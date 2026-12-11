"""Owner Admin API endpoints for the Customers directory."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import OwnerPrincipal, require_owner_session
from app.schemas.customers import (
    AdminCustomerDetailResponse,
    AdminCustomerListResponse,
    AdminCustomerUpdateRequest,
)
from app.services import customers as service

admin_router = APIRouter(prefix="/admin/customers", tags=["admin-customers"])


@admin_router.get("", response_model=AdminCustomerListResponse)
def list_admin_customers(
    search: str | None = Query(default=None, max_length=120),
    city_zone: str | None = Query(default=None, pattern="^(karachi|other_cities)$"),
    risk_flag: str | None = Query(default=None, pattern="^(normal|vip|watchlist)$"),
    repeat_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    principal: OwnerPrincipal = Depends(require_owner_session),
    db: Session = Depends(get_db),
):
    """List customer profiles with order aggregates, search, and zone/risk filters."""
    return service.list_customers(
        db,
        search=search,
        city_zone=city_zone,
        risk_flag=risk_flag,
        repeat_only=repeat_only,
        page=page,
        page_size=page_size,
    )


@admin_router.get("/{customer_id}", response_model=AdminCustomerDetailResponse)
def get_admin_customer(
    customer_id: uuid.UUID,
    principal: OwnerPrincipal = Depends(require_owner_session),
    db: Session = Depends(get_db),
):
    """Fetch a single customer's detailed profile, latest address, and order history."""
    detail = service.get_customer_detail(db, customer_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return detail


@admin_router.put("/{customer_id}", response_model=AdminCustomerDetailResponse)
def update_admin_customer(
    customer_id: uuid.UUID,
    payload: AdminCustomerUpdateRequest,
    principal: OwnerPrincipal = Depends(require_owner_session),
    db: Session = Depends(get_db),
):
    """Update a customer's VIP/Watchlist status or private owner notes."""
    detail = service.update_customer(db, customer_id, payload)
    if detail is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    db.commit()
    return detail
