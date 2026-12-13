"""Purchase orders: draft/confirmed CRUD + confirm/cancel (stock + supplier ledger)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_db, require_roles
from app.models.product import DEFAULT_WAREHOUSE, Product, ProductVariant, StockMovement
from app.models.supplier import Purchase, PurchaseLine, Supplier, SupplierMovement
from app.services.warehouse_stock import adjust_warehouse_balance, clean_warehouse, product_home_warehouse
from app.models.user import User
from app.schemas.purchase import (
    PurchaseCreate,
    PurchaseLineIn,
    PurchaseLineOut,
    PurchaseListItem,
    PurchaseOut,
    PurchaseUpdate,
)

router = APIRouter(prefix="/purchases", tags=["purchases"])

READ_ROLES = ("admin", "üretim", "muhasebe", "satış")
WRITE_ROLES = ("admin", "üretim", "muhasebe")

BH_IMPORT_MARKER = "BH_IMPORT:"


def _is_bh_import_note(note: str | None) -> bool:
    if not note:
        return False
    return BH_IMPORT_MARKER in note


def _refuse_bh_purchase(db: Session, purchase: Purchase) -> None:
    """BizimHesap aktarım alışları düzenlenemez / iptal edilemez."""
    if _is_bh_import_note(purchase.notes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="BizimHesap aktarım kayıtları düzenlenemez / iptal edilemez",
        )
    movs = (
        db.query(SupplierMovement)
        .filter(SupplierMovement.purchase_id == purchase.id)
        .all()
    )
    for mov in movs:
        if _is_bh_import_note(mov.note):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="BizimHesap aktarım kayıtları düzenlenemez / iptal edilemez",
            )


def _next_purchase_number(db: Session) -> str:
    year = date.today().year
    prefix = f"SA-{year}-"
    last = (
        db.query(Purchase.purchase_number)
        .filter(Purchase.purchase_number.like(f"{prefix}%"))
        .order_by(Purchase.purchase_number.desc())
        .first()
    )
    seq = 1
    if last and last[0]:
        try:
            seq = int(last[0].rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:04d}"


def _line_out(line: PurchaseLine) -> PurchaseLineOut:
    product_name = line.product.name if line.product is not None else None
    variant_name = line.variant.name if line.variant is not None else None
    return PurchaseLineOut(
        id=line.id,
        product_id=line.product_id,
        variant_id=line.variant_id,
        description=line.description,
        quantity=line.quantity,
        unit_cost=line.unit_cost,
        line_total=line.line_total,
        line_note=line.line_note,
        discount_amount=line.discount_amount or Decimal("0"),
        tax_rate=line.tax_rate or Decimal("0"),
        tax_amount=line.tax_amount or Decimal("0"),
        entered_unit_cost=getattr(line, "entered_unit_cost", None),
        entered_discount=getattr(line, "entered_discount", None),
        manual_total=getattr(line, "manual_total", None),
        product_name=product_name,
        variant_name=variant_name,
    )


def _purchase_list_item(p: Purchase) -> PurchaseListItem:
    return PurchaseListItem(
        id=p.id,
        purchase_number=p.purchase_number,
        supplier_id=p.supplier_id,
        supplier_name=p.supplier.name if p.supplier else "",
        purchase_date=p.purchase_date,
        invoice_no=getattr(p, "invoice_no", None),
        invoice_date=getattr(p, "invoice_date", None),
        status=p.status,
        subtotal=p.subtotal or Decimal("0"),
        tax_amount=p.tax_amount or Decimal("0"),
        discount_type=p.discount_type or "amount",
        discount_value=p.discount_value or Decimal("0"),
        discount_amount=p.discount_amount or Decimal("0"),
        total_amount=p.total_amount or Decimal("0"),
        notes=p.notes,
        is_free=bool(getattr(p, "is_free", False)),
        prices_include_tax=bool(getattr(p, "prices_include_tax", False)),
        created_at=p.created_at,
    )


def _purchase_out(p: Purchase) -> PurchaseOut:
    base = _purchase_list_item(p)
    return PurchaseOut(
        **base.model_dump(),
        lines=[_line_out(l) for l in p.lines],
        confirmed_at=p.confirmed_at,
        updated_at=p.updated_at,
    )


def _reload_purchase(db: Session, purchase_id: int) -> Purchase:
    return (
        db.query(Purchase)
        .options(
            joinedload(Purchase.supplier),
            joinedload(Purchase.lines).joinedload(PurchaseLine.product),
            joinedload(Purchase.lines).joinedload(PurchaseLine.variant),
        )
        .filter(Purchase.id == purchase_id)
        .one()
    )


_Q = Decimal("0.01")


def _q(v: Decimal) -> Decimal:
    return Decimal(v).quantize(_Q, rounding=ROUND_HALF_UP)


def _factor(rate: Decimal | None, include_tax: bool) -> Decimal:
    if not include_tax:
        return Decimal("1")
    r = Decimal(str(rate or 0))
    if r <= 0:
        return Decimal("1")
    return Decimal("1") + r / Decimal("100")


def _build_lines(
    db: Session, lines_in: list[PurchaseLineIn], *, include_tax: bool = False
) -> tuple[list[PurchaseLine], Decimal, bool, list[Decimal | None], list[Decimal | None]]:
    """Satırları kurar.

    Dönüş: (satırlar, ara toplam = Σ satır neti, oran_modu, elle KDV tutarları, KDV dahil elle tutar hedefleri).
    Girilen unit_cost / discount_amount / manual_total belgenin KDV moduna göredir; include_tax ise
    (1 + oran/100)'e bölünerek KDV hariç değerlere çevrilir.
    unit_cost brüt birim fiyat; line_total = miktar × birim − satır indirimi (KDV hariç).
    manual_total verilmişse satır neti (KDV hariç) = manual_total satırın
    indirim sonrası tutarıdır → net = manual_total / faktör; birim fiyat geri hesaplanır.
    oran_modu: herhangi bir satırda tax_rate / tax_amount geldiyse KDV satırlardan hesaplanır.
    """
    built: list[PurchaseLine] = []
    subtotal = Decimal("0")
    rate_mode = False
    manual: list[Decimal | None] = []
    incl_targets: list[Decimal | None] = []
    for row in lines_in:
        if row.product_id is not None:
            product = db.get(Product, row.product_id)
            if not product:
                raise HTTPException(status_code=400, detail=f"Ürün bulunamadı: {row.product_id}")
        if row.variant_id is not None:
            variant = db.get(ProductVariant, row.variant_id)
            if not variant:
                raise HTTPException(status_code=400, detail=f"Varyant bulunamadı: {row.variant_id}")
            if row.product_id is not None and variant.product_id != row.product_id:
                raise HTTPException(status_code=400, detail="Varyant ürünle eşleşmiyor")
        qty = Decimal(str(row.quantity))
        rate = Decimal(str(row.tax_rate or 0))
        factor = _factor(rate, include_tax)
        entered_cost = Decimal(str(row.unit_cost))
        entered_disc = Decimal(str(row.discount_amount or 0))
        manual_total = (
            _q(Decimal(str(row.manual_total))) if getattr(row, "manual_total", None) is not None else None
        )
        disc = _q(entered_disc / factor)
        if manual_total is not None:
            line_total = _q(manual_total / factor)
            gross = line_total + disc
            cost = (gross / qty) if qty > 0 else Decimal("0")
        else:
            cost = entered_cost / factor
            gross = _q(qty * cost)
            if disc > gross:
                disc = gross
            line_total = gross - disc
        subtotal += line_total
        if row.tax_rate is not None or row.tax_amount is not None:
            rate_mode = True
        manual.append(_q(Decimal(str(row.tax_amount))) if row.tax_amount is not None else None)
        # KDV dahil modda elle tutar: satır neti + KDV = girilen tutar olsun (yuvarlama farkı KDV'ye)
        incl_targets.append(manual_total if (include_tax and manual_total is not None) else None)
        built.append(
            PurchaseLine(
                product_id=row.product_id,
                variant_id=row.variant_id,
                description=row.description.strip(),
                quantity=qty,
                unit_cost=cost,
                line_total=line_total,
                line_note=((row.line_note or "").strip() or None),
                discount_amount=disc,
                tax_rate=rate,
                tax_amount=Decimal("0"),
                entered_unit_cost=entered_cost,
                entered_discount=entered_disc,
                manual_total=manual_total,
                warehouse=clean_warehouse(getattr(row, "warehouse", None)),
            )
        )
    return built, subtotal, rate_mode, manual, incl_targets


def _general_discount(subtotal: Decimal, dtype: str | None, dval: Decimal | None) -> Decimal:
    val = Decimal(str(dval or 0))
    if val <= 0 or subtotal <= 0:
        return Decimal("0")
    if (dtype or "amount") == "percent":
        return _q(subtotal * min(val, Decimal("100")) / Decimal("100"))
    return min(_q(val), subtotal)


def _apply_totals(
    purchase: Purchase,
    lines: list[PurchaseLine],
    *,
    rate_mode: bool,
    manual: list[Decimal | None] | None,
    legacy_tax: Decimal,
    incl_targets: list[Decimal | None] | None = None,
) -> None:
    """Fatura mantığı: ara toplam − genel indirim + KDV = genel toplam.

    Genel indirim satırlara net tutar oranında dağıtılır; her satırın KDV'si
    (satır neti − indirim payı) × oran ile ayrı hesaplanır. Oran modu yoksa
    (eski kayıtlar) başlık KDV'si olduğu gibi korunur.

    incl_targets: KDV dahil modda elle girilen satır tutarı (KDV dahil). Genel indirim yoksa
    satırın KDV'si, net + KDV = girilen tutar olacak şekilde yuvarlama farkını üstlenir.
    """
    subtotal = sum((l.line_total or Decimal("0") for l in lines), Decimal("0"))
    disc = _general_discount(subtotal, purchase.discount_type, purchase.discount_value)
    allocs: list[Decimal] = []
    remaining = disc
    for i, l in enumerate(lines):
        if i == len(lines) - 1:
            a = remaining
        else:
            a = _q(disc * (l.line_total or 0) / subtotal) if subtotal > 0 else Decimal("0")
        remaining -= a
        allocs.append(a)
    if rate_mode:
        tax = Decimal("0")
        man = manual or [None] * len(lines)
        tgts = list(incl_targets or [])
        tgts += [None] * (len(lines) - len(tgts))
        for l, a, m, t in zip(lines, allocs, man, tgts):
            if m is not None:
                l.tax_amount = m
            else:
                net = l.line_total or Decimal("0")
                base = max(Decimal("0"), net - a)
                l.tax_amount = _q(base * Decimal(str(l.tax_rate or 0)) / Decimal("100"))
                if t is not None and disc == 0:
                    l.tax_amount = max(Decimal("0"), _q(Decimal(str(t))) - net)
            tax += l.tax_amount
    else:
        for l in lines:
            l.tax_amount = Decimal("0")
        tax = _q(Decimal(str(legacy_tax or 0)))
    purchase.subtotal = subtotal
    purchase.discount_amount = disc
    purchase.tax_amount = tax
    purchase.total_amount = subtotal - disc + tax


def _line_warehouse(line: PurchaseLine, product: Product) -> str:
    """Alış satırının deposu: satırdaki depo, yoksa ürünün ana deposu (varsayılan Ana Depo)."""
    return clean_warehouse(getattr(line, "warehouse", None)) or product_home_warehouse(product)


def _apply_stock_delta(
    db: Session,
    purchase: Purchase,
    user_id: int | None,
    *,
    increase: bool,
    reason: str,
    note_prefix: str,
) -> None:
    """Increase (confirm) or decrease (cancel/edit) stock for purchase lines."""
    direction = "increase" if increase else "decrease"
    if _is_free(purchase) and not note_prefix.startswith("Bedelsiz"):
        note_prefix = f"Bedelsiz {note_prefix}" if note_prefix else "Bedelsiz alış "
    for line in purchase.lines:
        qty_int = int(line.quantity)
        if qty_int <= 0:
            continue
        if line.variant_id:
            variant = db.get(ProductVariant, line.variant_id)
            if not variant:
                continue
            product = db.get(Product, variant.product_id)
            if not product or product.product_type == "hizmet":
                continue
            before = variant.stock_qty or 0
            after = before + qty_int if increase else before - qty_int
            variant.stock_qty = after
            product.stock_qty = sum(v.stock_qty for v in product.variants)
            line_wh = _line_warehouse(line, product)
            adjust_warehouse_balance(
                db, product, variant, line_wh, qty_int if increase else -qty_int, aggregate_before=before
            )
            stock_at = datetime.combine(purchase.purchase_date, datetime.utcnow().time())
            db.add(
                StockMovement(
                    product_id=product.id,
                    variant_id=variant.id,
                    direction=direction,
                    quantity=qty_int,
                    qty_before=before,
                    qty_after=after,
                    reason=reason,
                    note=f"{note_prefix}{purchase.purchase_number}: {line.description}",
                    warehouse=line_wh,
                    created_by_user_id=user_id,
                    created_at=stock_at,
                )
            )
        elif line.product_id:
            product = db.get(Product, line.product_id)
            if not product or product.product_type == "hizmet":
                continue
            if product.variants:
                continue
            before = product.stock_qty or 0
            after = before + qty_int if increase else before - qty_int
            product.stock_qty = after
            line_wh = _line_warehouse(line, product)
            adjust_warehouse_balance(
                db, product, None, line_wh, qty_int if increase else -qty_int, aggregate_before=before
            )
            stock_at = datetime.combine(purchase.purchase_date, datetime.utcnow().time())
            db.add(
                StockMovement(
                    product_id=product.id,
                    variant_id=None,
                    direction=direction,
                    quantity=qty_int,
                    qty_before=before,
                    qty_after=after,
                    reason=reason,
                    note=f"{note_prefix}{purchase.purchase_number}: {line.description}",
                    warehouse=line_wh,
                    created_by_user_id=user_id,
                    created_at=stock_at,
                )
            )


def _purchase_stock_map(db: Session, purchase: Purchase) -> dict[tuple[int, int | None, str], int]:
    """Alış satırlarının stok etkisi: (ürün, varyant|None) → adet. _apply_stock_delta ile aynı kurallar."""
    out: dict[tuple[int, int | None, str], int] = {}
    for line in purchase.lines or []:
        qty_int = int(line.quantity or 0)
        if qty_int <= 0:
            continue
        if line.variant_id:
            variant = db.get(ProductVariant, line.variant_id)
            if not variant:
                continue
            product = db.get(Product, variant.product_id)
            if not product or product.product_type == "hizmet":
                continue
            key = (product.id, variant.id, _line_warehouse(line, product))
        elif line.product_id:
            product = db.get(Product, line.product_id)
            if not product or product.product_type == "hizmet":
                continue
            if product.variants:
                continue
            key = (product.id, None, _line_warehouse(line, product))
        else:
            continue
        out[key] = out.get(key, 0) + qty_int
    return out


def _apply_purchase_stock_diff(
    db: Session,
    purchase: Purchase,
    user_id: int | None,
    old_map: dict[tuple[int, int | None, str], int],
    new_map: dict[tuple[int, int | None, str], int],
) -> int:
    """Onaylı alış düzenlemesinde stok farkını tek hareketle yazar (değişmeyen satır → hareket yok)."""
    written = 0
    stock_at = datetime.combine(purchase.purchase_date, datetime.utcnow().time())
    label = _stock_label(purchase, "Alış düzenleme (fark) ")
    for key in sorted(set(old_map) | set(new_map), key=lambda k: (k[0], k[1] or 0, k[2])):
        delta = int(new_map.get(key, 0)) - int(old_map.get(key, 0))  # >0 → daha çok alındı → stok↑
        if delta == 0:
            continue
        pid, vid, wh = key
        product = db.get(Product, pid)
        if not product:
            continue
        variant = db.get(ProductVariant, vid) if vid else None
        target = variant if variant is not None else product
        before = int(target.stock_qty or 0)
        after = before + delta
        target.stock_qty = after
        if variant is not None:
            product.stock_qty = sum(int(v.stock_qty or 0) for v in product.variants)
        adjust_warehouse_balance(db, product, variant, wh, delta, aggregate_before=before)
        db.add(
            StockMovement(
                product_id=pid,
                variant_id=variant.id if variant else None,
                direction="increase" if delta > 0 else "decrease",
                quantity=abs(delta),
                qty_before=before,
                qty_after=after,
                reason="purchase_edit_diff",
                note=f"{label}{purchase.purchase_number}",
                warehouse=wh,
                created_by_user_id=user_id,
                created_at=stock_at,
            )
        )
        written += 1
    return written


def _purge_purchase_payments(db: Session, purchase: Purchase) -> None:
    """Bu alışa bağlı tedarikçi ödeme hareketleri + kasa/banka bacakları (alış borcu hariç)."""
    from app.models.finance import BankMovement, CashMovement

    movs = (
        db.query(SupplierMovement)
        .filter(
            SupplierMovement.purchase_id == purchase.id,
            SupplierMovement.movement_type != "purchase",
        )
        .all()
    )
    for mov in movs:
        if _is_bh_import_note(mov.note):
            continue
        db.query(CashMovement).filter(CashMovement.supplier_movement_id == mov.id).delete(
            synchronize_session=False
        )
        db.query(BankMovement).filter(BankMovement.supplier_movement_id == mov.id).delete(
            synchronize_session=False
        )
        db.delete(mov)


def _apply_stock_increase(db: Session, purchase: Purchase, user_id: int | None) -> None:
    _apply_stock_delta(
        db,
        purchase,
        user_id,
        increase=True,
        reason="Satın alma",
        note_prefix="",
    )


def _apply_stock_decrease(
    db: Session,
    purchase: Purchase,
    user_id: int | None,
    *,
    reason: str = "purchase_cancel",
    note_label: str = "Alış iptal ",
) -> None:
    _apply_stock_delta(
        db,
        purchase,
        user_id,
        increase=False,
        reason=reason,
        note_prefix=note_label,
    )


def _purge_purchase_ledger(db: Session, purchase: Purchase) -> None:
    """Remove supplier movements for this purchase and linked kasa/banka legs."""
    from app.models.finance import BankMovement, CashMovement

    movs = (
        db.query(SupplierMovement)
        .filter(SupplierMovement.purchase_id == purchase.id)
        .all()
    )
    for mov in movs:
        for m in (
            db.query(CashMovement)
            .filter(CashMovement.supplier_movement_id == mov.id)
            .all()
        ):
            db.delete(m)
        for m in (
            db.query(BankMovement)
            .filter(BankMovement.supplier_movement_id == mov.id)
            .all()
        ):
            db.delete(m)
        db.delete(mov)


def _clean_invoice_no(v: str | None) -> str | None:
    v = (v or "").strip()
    return v[:50] or None


def _is_free(purchase: Purchase) -> bool:
    return bool(getattr(purchase, "is_free", False))


def _stock_label(purchase: Purchase, label: str) -> str:
    """Stok hareketi not öneki — bedelsiz alışta 'Bedelsiz ' eklenir."""
    return f"Bedelsiz {label}" if _is_free(purchase) else label


def _zero_purchase_prices(purchase: Purchase) -> None:
    """Bedelsiz: satır alış fiyatları / indirimler, genel indirim ve KDV 0 → genel toplam 0."""
    for l in purchase.lines or []:
        l.unit_cost = Decimal("0")
        l.discount_amount = Decimal("0")
        l.line_total = Decimal("0")
        l.tax_amount = Decimal("0")
    purchase.discount_value = Decimal("0")
    purchase.discount_amount = Decimal("0")
    purchase.subtotal = Decimal("0")
    purchase.tax_amount = Decimal("0")
    purchase.total_amount = Decimal("0")


def _purchase_movement_note(purchase: Purchase) -> str:
    """Tedarikçi cari ekstre açıklaması: 'Satın alma SA-… · Fatura No …'."""
    note = f"Satın alma {purchase.purchase_number}"
    inv = (getattr(purchase, "invoice_no", None) or "").strip()
    if inv:
        note += f" · Fatura No {inv}"
    return note


def _sync_purchase_supplier_debit(db: Session, purchase: Purchase) -> None:
    """Ensure a single purchase-type debit matches total_amount (payments untouched)."""
    purchase_movs = (
        db.query(SupplierMovement)
        .filter(
            SupplierMovement.purchase_id == purchase.id,
            SupplierMovement.movement_type == "purchase",
        )
        .all()
    )
    total = purchase.total_amount or Decimal("0")
    if not purchase_movs:
        if total > 0:
            db.add(
                SupplierMovement(
                    supplier_id=purchase.supplier_id,
                    movement_type="purchase",
                    debit=total,
                    credit=Decimal("0"),
                    movement_date=purchase.purchase_date,
                    purchase_id=purchase.id,
                    note=_purchase_movement_note(purchase),
                )
            )
        return
    # Keep first; drop duplicate purchase debits (should be rare)
    primary = purchase_movs[0]
    for extra in purchase_movs[1:]:
        db.delete(extra)
    if total > 0:
        primary.debit = total
        primary.credit = Decimal("0")
        primary.movement_date = purchase.purchase_date
        primary.supplier_id = purchase.supplier_id
        primary.note = _purchase_movement_note(purchase)
    else:
        db.delete(primary)


def _confirm_purchase(db: Session, purchase: Purchase, user_id: int | None) -> None:
    if purchase.status == "confirmed":
        raise HTTPException(status_code=400, detail="Satın alma zaten onaylı")
    if purchase.status == "cancelled":
        raise HTTPException(status_code=400, detail="İptal edilmiş satın alma onaylanamaz")
    if not purchase.lines:
        raise HTTPException(status_code=400, detail="Satır olmadan onaylanamaz")

    if not _is_free(purchase) and Decimal(str(purchase.total_amount or 0)) <= 0:
        purchase.is_free = True
    _apply_stock_increase(db, purchase, user_id)

    total = purchase.total_amount or Decimal("0")
    if total > 0:
        db.add(
            SupplierMovement(
                supplier_id=purchase.supplier_id,
                movement_type="purchase",
                debit=total,
                credit=Decimal("0"),
                movement_date=purchase.purchase_date,
                purchase_id=purchase.id,
                note=_purchase_movement_note(purchase),
            )
        )

    purchase.status = "confirmed"
    purchase.confirmed_at = datetime.utcnow()
    purchase.updated_at = datetime.utcnow()


@router.get("", response_model=list[PurchaseListItem])
def list_purchases(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(*READ_ROLES)),
    q: str | None = Query(default=None),
    supplier_id: int | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    exclude_cancelled: bool = Query(default=False),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    skip: int = 0,
    limit: int = 200,
) -> list[PurchaseListItem]:
    query = db.query(Purchase).options(joinedload(Purchase.supplier))
    if supplier_id is not None:
        query = query.filter(Purchase.supplier_id == supplier_id)
    if status_filter:
        query = query.filter(Purchase.status == status_filter)
    elif exclude_cancelled:
        query = query.filter(Purchase.status != "cancelled")
    if from_date:
        query = query.filter(Purchase.purchase_date >= from_date)
    if to_date:
        query = query.filter(Purchase.purchase_date <= to_date)
    if q:
        like = f"%{q}%"
        query = query.outerjoin(Supplier).filter(
            or_(
                Purchase.purchase_number.ilike(like),
                Purchase.notes.ilike(like),
                Purchase.invoice_no.ilike(like),
                Supplier.name.ilike(like),
            )
        )
    rows = (
        query.order_by(Purchase.purchase_date.desc(), Purchase.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return [_purchase_list_item(p) for p in rows]


@router.post("", response_model=PurchaseOut, status_code=status.HTTP_201_CREATED)
def create_purchase(
    payload: PurchaseCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES)),
) -> PurchaseOut:
    supplier = db.get(Supplier, payload.supplier_id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Tedarikçi bulunamadı")

    number = payload.purchase_number.strip() if payload.purchase_number else None
    if number:
        if db.query(Purchase).filter(Purchase.purchase_number == number).first():
            raise HTTPException(status_code=400, detail="Satın alma numarası zaten kullanılıyor")
    else:
        number = _next_purchase_number(db)

    include_tax = bool(getattr(payload, "prices_include_tax", False))
    lines, _subtotal, rate_mode, manual, incl_targets = _build_lines(
        db, payload.lines, include_tax=include_tax
    )

    purchase = Purchase(
        purchase_number=number,
        supplier_id=payload.supplier_id,
        purchase_date=payload.purchase_date or date.today(),
        status="draft",
        notes=payload.notes,
        invoice_no=_clean_invoice_no(payload.invoice_no),
        invoice_date=payload.invoice_date,
        discount_type=payload.discount_type or "amount",
        discount_value=Decimal(str(payload.discount_value or 0)),
        created_by_user_id=user.id,
    )
    _apply_totals(
        purchase,
        lines,
        rate_mode=rate_mode,
        manual=manual,
        legacy_tax=Decimal(str(payload.tax_amount or 0)),
        incl_targets=incl_targets,
    )
    purchase.prices_include_tax = include_tax
    purchase.lines = lines
    # Bedelsiz: açıkça işaretlendiyse veya ürünlü alışın toplamı 0 TL ise
    purchase.is_free = bool(getattr(payload, "is_free", False)) or (
        bool(lines) and Decimal(str(purchase.total_amount or 0)) <= 0
    )
    if purchase.is_free:
        _zero_purchase_prices(purchase)
    db.add(purchase)
    db.flush()

    if payload.confirm:
        _confirm_purchase(db, purchase, user.id)

    db.commit()
    return _purchase_out(_reload_purchase(db, purchase.id))


@router.get("/{purchase_id}", response_model=PurchaseOut)
def get_purchase(
    purchase_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(*READ_ROLES)),
) -> PurchaseOut:
    purchase = (
        db.query(Purchase)
        .options(
            joinedload(Purchase.supplier),
            joinedload(Purchase.lines).joinedload(PurchaseLine.product),
            joinedload(Purchase.lines).joinedload(PurchaseLine.variant),
        )
        .filter(Purchase.id == purchase_id)
        .first()
    )
    if not purchase:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")
    return _purchase_out(purchase)


@router.get("/{purchase_id}/pdf")
def purchase_pdf(
    purchase_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(*READ_ROLES)),
):
    """Satın alma belgesi — antetli letterhead PDF."""
    from fastapi.responses import Response
    from app.models.settings_model import AppSetting
    from app.services.pdf import build_purchase_pdf
    from sqlalchemy.orm.exc import NoResultFound

    try:
        purchase = _reload_purchase(db, purchase_id)
    except NoResultFound:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")
    settings_map = {s.key: (s.value or "") for s in db.query(AppSetting).all()}
    pdf_bytes = build_purchase_pdf(purchase, settings_map)
    num = purchase.purchase_number or purchase_id
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="alis-{num}.pdf"'},
    )


@router.put("/{purchase_id}", response_model=PurchaseOut)
def update_purchase(
    purchase_id: int,
    payload: PurchaseUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES)),
) -> PurchaseOut:
    purchase = (
        db.query(Purchase)
        .options(joinedload(Purchase.lines))
        .filter(Purchase.id == purchase_id)
        .first()
    )
    if not purchase:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")
    if purchase.status == "cancelled":
        raise HTTPException(status_code=400, detail="İptal edilmiş satın alma düzenlenemez")

    _refuse_bh_purchase(db, purchase)

    data = payload.model_dump(exclude_unset=True)
    was_confirmed = purchase.status == "confirmed"
    lines_changing = "lines" in data and data["lines"] is not None

    # Confirmed: supplier change is unsafe (payments / cari history)
    if was_confirmed and "supplier_id" in data and data["supplier_id"] is not None:
        if data["supplier_id"] != purchase.supplier_id:
            raise HTTPException(
                status_code=400,
                detail="Onaylı alışta tedarikçi değiştirilemez (güvenli düzenleme)",
            )

    free_in = data.pop("is_free", None)
    was_free = _is_free(purchase)
    old_stock: dict[tuple[int, int | None, str], int] = {}
    if was_confirmed and lines_changing:
        # Düzenlemede stok farkı tek hareketle yazılır (aşağıda) — eski satırları geri alıp
        # yeniden girmek stok geçmişinde alışları çift gösteriyordu.
        old_stock = _purchase_stock_map(db, purchase)

    if "supplier_id" in data and data["supplier_id"] is not None and not was_confirmed:
        if not db.get(Supplier, data["supplier_id"]):
            raise HTTPException(status_code=404, detail="Tedarikçi bulunamadı")
        purchase.supplier_id = data["supplier_id"]
    if "purchase_date" in data and data["purchase_date"] is not None:
        purchase.purchase_date = data["purchase_date"]
    if "notes" in data:
        purchase.notes = data["notes"]
    if "invoice_no" in data:
        purchase.invoice_no = _clean_invoice_no(data["invoice_no"])
    if "invoice_date" in data:
        purchase.invoice_date = data["invoice_date"]
    legacy_tax = purchase.tax_amount or Decimal("0")
    if "tax_amount" in data and data["tax_amount"] is not None:
        legacy_tax = Decimal(str(data["tax_amount"]))
    discount_changing = False
    if "discount_type" in data and data["discount_type"] is not None:
        discount_changing = discount_changing or data["discount_type"] != (purchase.discount_type or "amount")
        purchase.discount_type = data["discount_type"]
    if "discount_value" in data and data["discount_value"] is not None:
        new_val = Decimal(str(data["discount_value"]))
        discount_changing = discount_changing or new_val != (purchase.discount_value or Decimal("0"))
        purchase.discount_value = new_val

    mode_in = data.pop("prices_include_tax", None)
    if mode_in is not None:
        purchase.prices_include_tax = bool(mode_in)
    include_tax = bool(getattr(purchase, "prices_include_tax", False))

    if lines_changing:
        lines_in = [PurchaseLineIn(**row) if isinstance(row, dict) else row for row in payload.lines or []]
        if not lines_in:
            raise HTTPException(status_code=400, detail="En az bir satır gerekli")
        prev_wh: dict[tuple[int | None, int | None], list[str | None]] = {}
        for old in purchase.lines:
            prev_wh.setdefault((old.product_id, old.variant_id), []).append(getattr(old, "warehouse", None))
        for row, raw in zip(lines_in, payload.lines or []):
            sent = raw.get("warehouse") if isinstance(raw, dict) else getattr(raw, "model_fields_set", {"warehouse"})
            has_wh = ("warehouse" in raw) if isinstance(raw, dict) else ("warehouse" in sent)
            if not has_wh:
                lst = prev_wh.get((row.product_id, row.variant_id)) or []
                row.warehouse = lst.pop(0) if lst else None
        purchase.lines.clear()
        db.flush()
        built, _subtotal, rate_mode, manual, incl_targets = _build_lines(
            db, lines_in, include_tax=include_tax
        )
        _apply_totals(
            purchase,
            built,
            rate_mode=rate_mode,
            manual=manual,
            legacy_tax=legacy_tax,
            incl_targets=incl_targets,
        )
        purchase.lines = built
    elif discount_changing or ("tax_amount" in data and data["tax_amount"] is not None):
        cur = list(purchase.lines)
        rate_mode = any((l.tax_rate or 0) > 0 for l in cur)
        _apply_totals(purchase, cur, rate_mode=rate_mode, manual=None, legacy_tax=legacy_tax)

    purchase.updated_at = datetime.utcnow()

    # Bedelsiz bayrağı
    zero_total = bool(purchase.lines) and Decimal(str(purchase.total_amount or 0)) <= 0
    if free_in is not None:
        purchase.is_free = bool(free_in) or zero_total
    elif lines_changing or discount_changing:
        purchase.is_free = zero_total
    elif zero_total:
        purchase.is_free = True
    if purchase.is_free and not zero_total:
        _zero_purchase_prices(purchase)

    if was_confirmed:
        if lines_changing:
            db.flush()
            _apply_purchase_stock_diff(
                db,
                purchase,
                user.id,
                old_stock,
                _purchase_stock_map(db, purchase),
            )
        _sync_purchase_supplier_debit(db, purchase)
        if purchase.is_free and not was_free:
            # Ücretli alış → bedelsiz: bu alışa bağlı tedarikçi ödemeleri (kasa/banka) geri alınır
            _purge_purchase_payments(db, purchase)

    db.commit()
    return _purchase_out(_reload_purchase(db, purchase_id))


@router.post("/{purchase_id}/confirm", response_model=PurchaseOut)
def confirm_purchase(
    purchase_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES)),
) -> PurchaseOut:
    purchase = (
        db.query(Purchase)
        .options(joinedload(Purchase.lines))
        .filter(Purchase.id == purchase_id)
        .first()
    )
    if not purchase:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")
    _confirm_purchase(db, purchase, user.id)
    db.commit()
    return _purchase_out(_reload_purchase(db, purchase_id))


@router.post("/{purchase_id}/cancel", response_model=PurchaseOut)
def cancel_purchase(
    purchase_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*WRITE_ROLES)),
) -> PurchaseOut:
    """Cancel draft or confirmed purchase.

    Confirmed: reverse stock ↑, purge supplier cari + linked kasa/banka, mark cancelled.
    Draft: status only. BH_IMPORT refused.
    """
    purchase = (
        db.query(Purchase)
        .options(joinedload(Purchase.lines))
        .filter(Purchase.id == purchase_id)
        .first()
    )
    if not purchase:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")
    if purchase.status == "cancelled":
        raise HTTPException(status_code=400, detail="Zaten iptal edilmiş")

    _refuse_bh_purchase(db, purchase)

    if purchase.status == "confirmed":
        _apply_stock_decrease(
            db,
            purchase,
            user.id,
            reason="purchase_cancel",
            note_label="Alış iptal ",
        )
        _purge_purchase_ledger(db, purchase)

    purchase.status = "cancelled"
    purchase.updated_at = datetime.utcnow()
    db.commit()

    from app.services.audit import write_audit

    write_audit(
        user_id=user.id,
        action="update",
        entity_type="purchase",
        entity_id=purchase_id,
        detail={
            "purchase_number": purchase.purchase_number,
            "status": "cancelled",
            "ledger_purged": True,
        },
    )
    return _purchase_out(_reload_purchase(db, purchase_id))


@router.delete("/{purchase_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_purchase(
    purchase_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "muhasebe")),
) -> None:
    """Delete purchase; if confirmed, reverse stock and purge supplier + finance legs."""
    from app.services.audit import write_audit

    purchase = (
        db.query(Purchase)
        .options(joinedload(Purchase.lines))
        .filter(Purchase.id == purchase_id)
        .first()
    )
    if not purchase:
        raise HTTPException(status_code=404, detail="Satın alma bulunamadı")

    _refuse_bh_purchase(db, purchase)

    _purge_purchase_ledger(db, purchase)

    if purchase.status == "confirmed":
        _apply_stock_decrease(
            db,
            purchase,
            user.id,
            reason="purchase_cancel",
            note_label="Alış silindi ",
        )

    number = purchase.purchase_number
    db.delete(purchase)
    db.commit()
    write_audit(
        user_id=user.id,
        action="delete",
        entity_type="purchase",
        entity_id=purchase_id,
        detail={"purchase_number": number},
    )
