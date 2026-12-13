from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class PurchaseLineIn(BaseModel):
    product_id: int | None = None
    variant_id: int | None = None
    description: str = Field(min_length=1, max_length=255)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)
    line_note: str | None = Field(default=None, max_length=2000)
    # Satır indirimi (₺) — unit_cost brüt birim fiyattır
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    # KDV oranı (%). None → eski davranış (KDV başlıktaki tax_amount ile gelir)
    tax_rate: Decimal | None = Field(default=None, ge=0, le=100)
    # Elle KDV tutarı (eski kayıtlarda dağıtılmış başlık KDV'si); verilirse orandan hesaplanmaz
    tax_amount: Decimal | None = Field(default=None, ge=0)
    # Elle girilen satır tutarı (belgenin KDV moduna göre: KDV dahil modda KDV dahil tutar).
    # Verilirse satır neti (KDV hariç) bundan hesaplanır; birim fiyat buna göre geri hesaplanır.
    manual_total: Decimal | None = Field(default=None, ge=0)
    # Girilecek depo (boşsa ürünün ana deposu / Ana Depo)
    warehouse: str | None = Field(default=None, max_length=100)


class PurchaseLineOut(BaseModel):
    id: int
    product_id: int | None = None
    variant_id: int | None = None
    description: str
    quantity: Decimal
    unit_cost: Decimal
    line_total: Decimal
    line_note: str | None = None
    discount_amount: Decimal = Decimal("0")
    tax_rate: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    entered_unit_cost: Decimal | None = None
    entered_discount: Decimal | None = None
    manual_total: Decimal | None = None
    warehouse: str | None = None
    product_name: str | None = None
    variant_name: str | None = None

    model_config = {"from_attributes": True}


class PurchaseCreate(BaseModel):
    supplier_id: int
    purchase_date: date | None = None
    purchase_number: str | None = None
    invoice_no: str | None = Field(default=None, max_length=50)
    invoice_date: date | None = None
    notes: str | None = None
    tax_amount: Decimal = Decimal("0")
    discount_type: Literal["amount", "percent"] = "amount"
    discount_value: Decimal = Field(default=Decimal("0"), ge=0)
    lines: list[PurchaseLineIn] = Field(min_length=1)
    confirm: bool = False
    # Bedelsiz (0 TL) alış — satır alış fiyatları 0'a çekilir, tedarikçi cari borcu yazılmaz, stok artar
    is_free: bool = False
    # Girilen fiyatlar KDV dahil mi
    prices_include_tax: bool = False


class PurchaseUpdate(BaseModel):
    supplier_id: int | None = None
    purchase_date: date | None = None
    invoice_no: str | None = Field(default=None, max_length=50)
    invoice_date: date | None = None
    notes: str | None = None
    tax_amount: Decimal | None = None
    discount_type: Literal["amount", "percent"] | None = None
    discount_value: Decimal | None = Field(default=None, ge=0)
    lines: list[PurchaseLineIn] | None = None
    is_free: bool | None = None
    prices_include_tax: bool | None = None


class PurchaseListItem(BaseModel):
    id: int
    purchase_number: str
    supplier_id: int
    supplier_name: str
    purchase_date: date
    invoice_no: str | None = None
    invoice_date: date | None = None
    status: str
    subtotal: Decimal
    tax_amount: Decimal
    discount_type: str = "amount"
    discount_value: Decimal = Decimal("0")
    discount_amount: Decimal = Decimal("0")
    total_amount: Decimal
    notes: str | None = None
    is_free: bool = False
    prices_include_tax: bool = False
    created_at: datetime

    model_config = {"from_attributes": True}


class PurchaseOut(PurchaseListItem):
    lines: list[PurchaseLineOut] = []
    confirmed_at: datetime | None = None
    updated_at: datetime
