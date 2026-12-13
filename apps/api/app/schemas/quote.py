from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.quote import DEFAULT_QUOTE_STATUS, QUOTE_STATUSES


class QuoteLineBase(BaseModel):
    product_id: int | None = None
    variant_id: int | None = None
    description: str = Field(min_length=1, max_length=255)
    quantity: int = Field(default=1, ge=1)
    size: str | None = None
    color: str | None = None
    print_type: str | None = None
    unit_price: Decimal = Field(default=Decimal("0"), ge=0)
    discount_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    # KDV oranı (%) — 0: KDV'siz
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)


class QuoteLineCreate(QuoteLineBase):
    pass


class QuoteLineOut(QuoteLineBase):
    id: int
    line_total: Decimal

    model_config = {"from_attributes": True}


class QuoteCreate(BaseModel):
    customer_id: int | None = None
    quote_number: str | None = Field(default=None, max_length=50)
    status: str = DEFAULT_QUOTE_STATUS
    notes: str | None = None
    valid_until: date | None = None
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    # Cari hesabı olmayan kişi için elle müşteri (customer_id boşken)
    manual_name: str | None = Field(default=None, max_length=255)
    manual_phone: str | None = Field(default=None, max_length=50)
    manual_email: str | None = Field(default=None, max_length=255)
    manual_address: str | None = None
    lines: list[QuoteLineCreate] = Field(default_factory=list, min_length=1)

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in QUOTE_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(QUOTE_STATUSES)}")
        return v


class QuoteUpdate(BaseModel):
    customer_id: int | None = None
    quote_number: str | None = Field(default=None, max_length=50)
    status: str | None = None
    notes: str | None = None
    valid_until: date | None = None
    discount_amount: Decimal | None = Field(default=None, ge=0)
    manual_name: str | None = Field(default=None, max_length=255)
    manual_phone: str | None = Field(default=None, max_length=50)
    manual_email: str | None = Field(default=None, max_length=255)
    manual_address: str | None = None
    lines: list[QuoteLineCreate] | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in QUOTE_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(QUOTE_STATUSES)}")
        return v


class QuoteListItem(BaseModel):
    id: int
    quote_number: str
    customer_id: int | None
    customer_name: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    customer_address: str | None = None
    is_manual_customer: bool = False
    manual_name: str | None = None
    manual_phone: str | None = None
    manual_email: str | None = None
    manual_address: str | None = None
    status: str
    subtotal: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    total_amount: Decimal
    discount_amount: Decimal
    valid_until: date | None = None
    notes: str | None = None
    converted_order_id: int | None = None
    is_cancelled: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class QuoteOut(QuoteListItem):
    lines: list[QuoteLineOut] = []


class QuoteConvertIn(BaseModel):
    """Elle müşterili teklif dönüşümü: customer = müşteri kartı oluştur, retail = müşterisiz (perakende) satış."""

    mode: Literal["customer", "retail"] | None = None


class QuoteConvertOut(BaseModel):
    quote: QuoteOut
    order_id: int
    order_number: str
