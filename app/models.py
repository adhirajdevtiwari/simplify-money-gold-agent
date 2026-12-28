"""Request models. Validation of money happens in the services, not here."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64, examples=["user-1"])
    message: str = Field(..., min_length=1, max_length=2000, examples=["buy 500"])
    idempotency_key: Optional[str] = Field(None, max_length=200)


class PurchaseRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    amount_paise: Optional[int] = Field(None, ge=0, examples=[50000])
    amount_rupees: Optional[str] = Field(None, examples=["500.00"])
    idempotency_key: Optional[str] = Field(None, max_length=200)


class SipCreateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    amount_paise: Optional[int] = Field(None, ge=0)
    amount_rupees: Optional[str] = None
    frequency: Literal["daily", "weekly", "monthly"] = "monthly"
    anchor_day: Optional[int] = Field(None, ge=1, le=31)
    anchor_weekday: Optional[int] = Field(None, ge=0, le=6, description="0=Monday .. 6=Sunday")
    start_date: Optional[date] = None
    idempotency_key: Optional[str] = Field(None, max_length=200)
