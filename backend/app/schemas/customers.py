"""Pydantic schemas for the Admin Customers directory."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AdminCustomerSummarySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    phone: str
    full_name: str
    email: str | None = None
    city: str | None = None
    province: str | None = None
    city_zone: Literal["karachi", "other_cities"] = "other_cities"
    risk_flag: Literal["normal", "vip", "watchlist"] = "normal"
    admin_notes: str | None = None
    order_count: int = 0
    delivered_count: int = 0
    rto_count: int = 0
    cancelled_count: int = 0
    total_spent_minor: int = 0
    first_order_at: datetime | None = None
    last_order_at: datetime | None = None


class AdminCustomerKpiSummarySchema(BaseModel):
    total_customers: int = 0
    repeat_customers: int = 0
    karachi_customers: int = 0
    other_city_customers: int = 0
    vip_customers: int = 0
    watchlist_customers: int = 0


class AdminCustomerListResponse(BaseModel):
    items: list[AdminCustomerSummarySchema]
    total: int
    page: int
    page_size: int
    kpis: AdminCustomerKpiSummarySchema


class AdminCustomerOrderBriefSchema(BaseModel):
    id: uuid.UUID
    order_number: str
    placed_at: datetime
    total_minor: int
    shipping_fee_minor: int
    payment_method: str
    payment_status: str
    order_status: str
    shipping_city: str
    shipping_province: str
    shipping_address_line1: str


class AdminCustomerDetailResponse(AdminCustomerSummarySchema):
    last_address_line1: str | None = None
    last_address_line2: str | None = None
    postal_code: str | None = None
    orders: list[AdminCustomerOrderBriefSchema] = Field(default_factory=list)


class AdminCustomerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_flag: Literal["normal", "vip", "watchlist"] | None = None
    admin_notes: str | None = Field(default=None, max_length=2000)
