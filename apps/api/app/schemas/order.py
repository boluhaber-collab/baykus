from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.payment_split import PaymentLineIn

from app.models.order import (
    DEFAULT_DESIGN_STATUS,
    DEFAULT_ORDER_STATUS,
    DESIGN_STATUSES,
    ORDER_CHANNELS,
    ORDER_STATUSES,
    normalize_design_status,
)


class OrderLineBase(BaseModel):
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
    line_note: str | None = Field(default=None, max_length=2000)
    # KDV oranı (%) — satır KDV'si genel indirim payı düşülmüş net üzerinden hesaplanır
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    # Satır deposu (boş / gönderilmezse: düzenlemede önceki satırın deposu, yoksa ürünün deposu)
    warehouse: str | None = Field(default=None, max_length=100)


class OrderLineCreate(OrderLineBase):
    pass


class OrderLineOut(OrderLineBase):
    id: int
    line_total: Decimal
    tax_amount: Decimal = Decimal("0")

    model_config = {"from_attributes": True}


class PaymentOut(BaseModel):
    id: int
    amount: Decimal
    method: str
    status: str
    paid_at: datetime
    notes: str | None = None

    model_config = {"from_attributes": True}


class OrderStatusHistoryOut(BaseModel):
    id: int
    from_status: str | None
    to_status: str
    note: str | None
    changed_by_user_id: int | None
    created_at: datetime

    model_config = {"from_attributes": True}


class OrderCreate(BaseModel):
    customer_id: int | None = None
    order_number: str | None = Field(default=None, max_length=50)
    status: str = DEFAULT_ORDER_STATUS
    notes: str | None = None
    due_date: date | None = None
    delivery_date: date | None = None
    # Satış / tahsilat işlem tarihi — geçmiş tarih serbest (boş = bugün)
    movement_date: date | None = None
    channel: str = "mağaza"
    design_status: str = DEFAULT_DESIGN_STATUS
    design_notes: str | None = None
    design_approved_at: datetime | None = None
    design_whatsapp_at: datetime | None = None
    deposit_amount: Decimal = Field(default=Decimal("0"), ge=0)
    # Eski istemciler: genel indirim ₺ tutarı. Yeni: discount_type + discount_value (fatura altı)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    discount_type: Literal["amount", "percent"] | None = None
    discount_value: Decimal | None = Field(default=None, ge=0)
    lines: list[OrderLineCreate] = Field(default_factory=list, min_length=1)
    # Optional split deposit (BizimHesap-style); sum used as deposit when deposit_amount is 0
    payments: list[PaymentLineIn] | None = None
    # Bedelsiz (0 TL) satış — satır fiyatları 0'a çekilir, ödeme/cari yazılmaz, stok düşer
    is_free: bool = False

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in ORDER_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(ORDER_STATUSES)}")
        return v

    @field_validator("design_status")
    @classmethod
    def validate_design_status(cls, v: str) -> str:
        normalized = normalize_design_status(v)
        if normalized not in DESIGN_STATUSES:
            raise ValueError(f"Geçersiz tasarım durumu. İzin verilen: {', '.join(DESIGN_STATUSES)}")
        return normalized


class OrderUpdate(BaseModel):
    customer_id: int | None = None
    order_number: str | None = Field(default=None, max_length=50)
    status: str | None = None
    notes: str | None = None
    due_date: date | None = None
    delivery_date: date | None = None
    channel: str | None = None
    design_status: str | None = None
    design_notes: str | None = None
    design_approved_at: datetime | None = None
    design_whatsapp_at: datetime | None = None
    deposit_amount: Decimal | None = Field(default=None, ge=0)
    discount_amount: Decimal | None = Field(default=None, ge=0)
    discount_type: Literal["amount", "percent"] | None = None
    discount_value: Decimal | None = Field(default=None, ge=0)
    lines: list[OrderLineCreate] | None = None
    is_free: bool | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str | None) -> str | None:
        if v is not None and v not in ORDER_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(ORDER_STATUSES)}")
        return v

    @field_validator("design_status")
    @classmethod
    def validate_design_status(cls, v: str | None) -> str | None:
        if v is None:
            return v
        normalized = normalize_design_status(v)
        if normalized not in DESIGN_STATUSES:
            raise ValueError(f"Geçersiz tasarım durumu. İzin verilen: {', '.join(DESIGN_STATUSES)}")
        return normalized


class OrderStatusChange(BaseModel):
    status: str
    note: str | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in ORDER_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(ORDER_STATUSES)}")
        return v


class OrderListItem(BaseModel):
    id: int
    order_number: str
    customer_id: int | None
    customer_name: str | None = None
    customer_phone: str | None = None
    status: str
    total_amount: Decimal
    deposit_amount: Decimal
    paid_amount: Decimal
    remaining_amount: Decimal
    due_date: date | None = None
    delivery_date: date | None = None
    channel: str | None = None
    design_status: str | None = None
    design_notes: str | None = None
    design_approved_at: datetime | None = None
    design_whatsapp_at: datetime | None = None
    notes: str | None = None
    is_free: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class OrderOut(OrderListItem):
    discount_amount: Decimal
    discount_type: str = "amount"
    discount_value: Decimal = Decimal("0")
    subtotal: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    lines: list[OrderLineOut] = []
    payments: list[PaymentOut] = []
    status_history: list[OrderStatusHistoryOut] = []


class KanbanCard(BaseModel):
    id: int
    order_number: str
    customer_name: str | None = None
    status: str
    total_amount: float
    remaining_amount: float
    due_date: date | None = None
    channel: str | None = None
    design_status: str | None = None


class KanbanColumn(BaseModel):
    key: str
    label: str
    items: list[KanbanCard]


class KanbanBoard(BaseModel):
    columns: list[KanbanColumn]


class PaymentCreate(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0)
    method: str = Field(default="nakit", max_length=50)
    notes: str | None = None
    # Geçmiş tarihli tahsilat serbest; None = şimdi
    paid_at: datetime | None = None
    post_to_cari: bool = True
    post_to_finance: bool = True
    finance_method: str | None = Field(default=None, pattern="^(cash|bank)$")
    bank_account_id: int | None = None
    cash_register_id: int | None = None
    # Multi-account split — when set, one Payment + finance movement per line
    payments: list[PaymentLineIn] | None = None

    @model_validator(mode="after")
    def require_amount_or_payments(self) -> "PaymentCreate":
        if self.payments:
            total = sum((p.amount for p in self.payments), Decimal("0"))
            if total <= 0:
                raise ValueError("Ödeme satırları toplamı sıfırdan büyük olmalı")
            if self.amount is None:
                object.__setattr__(self, "amount", total)
            elif abs(self.amount - total) > Decimal("0.02"):
                raise ValueError("Tutar, ödeme satırları toplamı ile eşleşmeli")
        elif self.amount is None:
            raise ValueError("amount veya payments gerekli")
        return self


class BulkStatusChange(BaseModel):
    ids: list[int] = Field(min_length=1)
    status: str
    note: str | None = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        if v not in ORDER_STATUSES:
            raise ValueError(f"Geçersiz durum. İzin verilen: {', '.join(ORDER_STATUSES)}")
        return v


class DesignApprovalUpdate(BaseModel):
    """Tasarım Onay Akışı — masaüstü siparis_detay paneli."""

    design_status: str | None = None
    design_notes: str | None = None
    design_approved_at: datetime | None = None
    design_whatsapp_at: datetime | None = None
    mark_whatsapp_sent: bool = False

    @field_validator("design_status")
    @classmethod
    def validate_design_status(cls, v: str | None) -> str | None:
        if v is None:
            return v
        normalized = normalize_design_status(v)
        if normalized not in DESIGN_STATUSES:
            raise ValueError(f"Geçersiz tasarım durumu. İzin verilen: {', '.join(DESIGN_STATUSES)}")
        return normalized


class BulkStatusResult(BaseModel):
    updated: int
    failed: list[dict] = []
