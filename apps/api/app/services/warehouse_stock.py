"""Depo bazlı stok bakiyesi (warehouse_stocks) — satış / alış stok hareketleriyle birlikte güncellenir."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.product import DEFAULT_WAREHOUSE, Product, ProductVariant


def clean_warehouse(name: str | None) -> str | None:
    v = (name or "").strip()
    return v[:100] or None


def product_home_warehouse(product: Product) -> str:
    return (getattr(product, "warehouse", None) or DEFAULT_WAREHOUSE).strip() or DEFAULT_WAREHOUSE


def adjust_warehouse_balance(
    db: Session,
    product: Product,
    variant: ProductVariant | None,
    warehouse: str | None,
    delta: int,
    *,
    aggregate_before: int,
) -> None:
    """Seçilen deponun bakiyesini delta kadar değiştirir (delta < 0 → düşüş).

    aggregate_before: değişiklikten ÖNCEKİ ürün/varyant toplam stoğu — ürünün hiç depo satırı
    yoksa eski (legacy) stok ürünün kendi deposuna yazılır.
    Toplam stok (stock_qty) burada değiştirilmez; çağıran kendi mantığıyla günceller.
    """
    if not delta:
        return
    from app.models.warehouse import WarehouseStock

    wh = clean_warehouse(warehouse) or product_home_warehouse(product)
    vid = variant.id if variant is not None else None
    vkey = int(vid or 0)
    rows = (
        db.query(WarehouseStock)
        .filter(WarehouseStock.product_id == product.id, WarehouseStock.variant_key == vkey)
        .all()
    )
    if not rows:
        home = product_home_warehouse(product)
        seed = WarehouseStock(
            product_id=product.id,
            variant_id=vid,
            variant_key=vkey,
            warehouse=home,
            quantity=int(aggregate_before or 0),
        )
        db.add(seed)
        db.flush()
        rows = [seed]
    row = next((r for r in rows if r.warehouse == wh), None)
    if row is None:
        row = next((r for r in rows if (r.warehouse or "").casefold() == wh.casefold()), None)
    if row is None:
        row = WarehouseStock(
            product_id=product.id, variant_id=vid, variant_key=vkey, warehouse=wh, quantity=0
        )
        db.add(row)
        db.flush()
    row.quantity = int(row.quantity or 0) + int(delta)
    db.flush()
