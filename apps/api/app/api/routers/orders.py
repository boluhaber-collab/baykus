from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload

from app.core.deps import get_db, require_roles
from app.models.customer import Customer
from app.models.order import (
    DEFAULT_DESIGN_STATUS,
    DEFAULT_ORDER_STATUS,
    INVOICE_DIRECT_CHANNELS,
    ORDER_STATUSES,
    DESIGN_STATUSES,
    ORDER_CHANNELS,
    Order,
    OrderDesignFile,
    OrderLine,
    OrderStatusHistory,
    Payment,
    normalize_design_status,
)
from app.models.user import User
from app.schemas.design_file import OrderDesignFileOut
from app.services.audit import write_audit
from app.services import design_files as design_store
from app.schemas.order import (
    BulkStatusChange,
    BulkStatusResult,
    DesignApprovalUpdate,
    KanbanBoard,
    KanbanCard,
    KanbanColumn,
    OrderCreate,
    OrderListItem,
    OrderOut,
    OrderStatusChange,
    OrderUpdate,
    PaymentCreate,
    PaymentOut,
)

router = APIRouter(prefix="/orders", tags=["orders"])


def _dec(value: Decimal | float | int | None) -> Decimal:
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


_Q = Decimal("0.01")


def _is_free(order: Order) -> bool:
    return bool(getattr(order, "is_free", False))


def _zero_order_prices(order: Order) -> None:
    """Bedelsiz: tüm satır birim fiyatları / indirimler ve genel indirim 0 → genel toplam 0."""
    for l in order.lines or []:
        l.unit_price = Decimal("0")
        l.discount_rate = Decimal("0")
        l.discount_amount = Decimal("0")
        l.line_total = Decimal("0")
        l.tax_amount = Decimal("0")
    order.discount_value = Decimal("0")
    order.discount_amount = Decimal("0")
    _recompute_total(order)


def _sale_stock_note(order: Order, label: str) -> str:
    prefix = "Bedelsiz " if _is_free(order) else ""
    return f"{prefix}{label} {order.order_number}"


def _q(value: Decimal | float | int | None) -> Decimal:
    return _dec(value).quantize(_Q, rounding=ROUND_HALF_UP)


def _line_total(qty: int, unit_price: Decimal, discount_amount: Decimal) -> Decimal:
    """KDV hariç satır neti = miktar × birim − satır indirimi (negatife düşmez)."""
    raw = _q(_dec(unit_price) * Decimal(qty))
    return max(raw - _q(discount_amount), Decimal("0"))


def _paid_amount(order: Order) -> Decimal:
    return sum((_dec(p.amount) for p in order.payments), Decimal("0"))


def _remaining(order: Order) -> Decimal:
    paid = _paid_amount(order)
    # Deposit counts toward paid if no explicit payments yet
    effective_paid = paid if paid > 0 else _dec(order.deposit_amount)
    remaining = _dec(order.total_amount) - effective_paid
    return max(remaining, Decimal("0"))


def _customer_name(order: Order) -> str | None:
    if order.customer is not None:
        return order.customer.name
    return None


def _to_list_item(order: Order) -> OrderListItem:
    paid = _paid_amount(order)
    effective_paid = paid if paid > 0 else _dec(order.deposit_amount)
    phone = None
    if order.customer is not None:
        phone = getattr(order.customer, "phone", None)
    raw_design = getattr(order, "design_status", None)
    return OrderListItem(
        id=order.id,
        order_number=order.order_number,
        customer_id=order.customer_id,
        customer_name=_customer_name(order),
        customer_phone=phone,
        status=order.status,
        total_amount=_dec(order.total_amount),
        deposit_amount=_dec(order.deposit_amount),
        paid_amount=effective_paid,
        remaining_amount=_remaining(order),
        due_date=order.due_date,
        delivery_date=getattr(order, "delivery_date", None),
        channel=getattr(order, "channel", None),
        design_status=normalize_design_status(raw_design) if raw_design else raw_design,
        design_notes=getattr(order, "design_notes", None),
        design_approved_at=getattr(order, "design_approved_at", None),
        design_whatsapp_at=getattr(order, "design_whatsapp_at", None),
        notes=order.notes,
        is_free=bool(getattr(order, "is_free", False)),
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def _to_out(order: Order) -> OrderOut:
    base = _to_list_item(order)
    return OrderOut(
        **base.model_dump(),
        discount_amount=_dec(order.discount_amount),
        discount_type=order.discount_type or "amount",
        discount_value=_dec(order.discount_value),
        subtotal=_dec(order.subtotal),
        tax_amount=_dec(order.tax_amount),
        lines=order.lines,
        payments=order.payments,
        status_history=order.status_history,
    )


def _general_discount(subtotal: Decimal, dtype: str | None, value: Decimal) -> Decimal:
    if value <= 0 or subtotal <= 0:
        return Decimal("0")
    if (dtype or "amount") == "percent":
        return _q(subtotal * min(value, Decimal("100")) / Decimal("100"))
    return min(_q(value), subtotal)


def _recompute_total(order: Order) -> None:
    """Fatura mantığı (frontend lib/invoiceTotals.ts ile birebir):
    Σ satır neti − genel indirim (satırlara netleri oranında dağıtılır, son satır kalanı alır)
    + satır KDV'leri ((net − indirim payı) × oran / 100) = Vergiler Dahil Genel Toplam.
    Eski siparişlerde KDV 0 → toplam = Σ net − indirim (önceki formülle aynı).
    """
    lines = list(order.lines or [])
    # Eski istemci/sunucu yolu: yalnız discount_amount (₺) set edilmişse ₺ indirim olarak al
    if _dec(order.discount_value) <= 0 and _dec(order.discount_amount) > 0:
        order.discount_type = "amount"
        order.discount_value = _q(order.discount_amount)
    subtotal = sum((_dec(l.line_total) for l in lines), Decimal("0"))
    disc = _general_discount(subtotal, order.discount_type, _dec(order.discount_value))
    remaining = disc
    tax = Decimal("0")
    for i, l in enumerate(lines):
        net = _dec(l.line_total)
        if i == len(lines) - 1:
            alloc = remaining
        else:
            alloc = _q(disc * net / subtotal) if subtotal > 0 else Decimal("0")
        remaining -= alloc
        rate = _dec(l.tax_rate)
        l.tax_amount = _q(max(Decimal("0"), net - alloc) * rate / Decimal("100")) if rate > 0 else Decimal("0")
        tax += l.tax_amount
    order.subtotal = subtotal
    order.discount_amount = disc
    order.tax_amount = tax
    order.total_amount = max(subtotal - disc + tax, Decimal("0"))


def _apply_discount_input(order: Order, data: dict) -> bool:
    """discount_type/discount_value (yeni) veya discount_amount (eski ₺) girdisini uygular.
    Dönüş: indirim girdisi değişti mi."""
    dtype = data.get("discount_type")
    dval = data.get("discount_value")
    if dval is not None or dtype is not None:
        new_type = dtype or order.discount_type or "amount"
        new_val = _q(dval) if dval is not None else _dec(order.discount_value)
        changed = new_type != (order.discount_type or "amount") or new_val != _dec(order.discount_value)
        order.discount_type = new_type
        order.discount_value = new_val
        order.discount_amount = Decimal("0")  # yeniden hesaplanır
        return changed
    if data.get("discount_amount") is not None:
        new_val = _q(data["discount_amount"])
        changed = (order.discount_type or "amount") != "amount" or new_val != _dec(order.discount_value)
        order.discount_type = "amount"
        order.discount_value = new_val
        order.discount_amount = new_val
        return changed
    return False


def _replace_lines(order: Order, lines_payload: list) -> None:
    from app.services.warehouse_stock import clean_warehouse

    # Düzenlemede depo gönderilmeyen satır (ör. sipariş düzenleme formu) önceki satırın deposunu korur
    prev_wh: dict[tuple[int | None, int | None], list[str | None]] = {}
    for old in list(order.lines or []):
        prev_wh.setdefault((old.product_id, old.variant_id), []).append(getattr(old, "warehouse", None))
    order.lines.clear()
    for item in lines_payload:
        if hasattr(item, "model_dump"):
            data = item.model_dump()
            if "warehouse" not in getattr(item, "model_fields_set", {"warehouse"}):
                data.pop("warehouse", None)
        else:
            data = dict(item)
        discount_amount = _dec(data.get("discount_amount"))
        unit_price = _dec(data.get("unit_price"))
        qty = int(data.get("quantity") or 1)
        # If discount_rate given and discount_amount is 0, derive amount
        rate = _dec(data.get("discount_rate"))
        if rate > 0 and discount_amount == 0:
            discount_amount = _q(unit_price * Decimal(qty) * rate / Decimal("100"))
        line = OrderLine(
            product_id=data.get("product_id"),
            variant_id=data.get("variant_id"),
            description=data["description"],
            quantity=qty,
            size=data.get("size"),
            color=data.get("color"),
            print_type=data.get("print_type"),
            unit_price=unit_price,
            discount_rate=rate,
            discount_amount=discount_amount,
            line_total=_line_total(qty, unit_price, discount_amount),
            line_note=((data.get("line_note") or "").strip() or None),
            tax_rate=_q(data.get("tax_rate")),
            tax_amount=Decimal("0"),
        )
        wh = clean_warehouse(data.get("warehouse"))
        if wh is None and "warehouse" not in data:
            bucket = prev_wh.get((data.get("product_id"), data.get("variant_id")))
            if bucket:
                wh = bucket.pop(0)
        elif wh is None:
            bucket = prev_wh.get((data.get("product_id"), data.get("variant_id")))
            if bucket:
                bucket.pop(0)
        line.warehouse = wh
        order.lines.append(line)
    _recompute_total(order)


def _next_order_number(db: Session) -> str:
    year = datetime.utcnow().year
    prefix = f"SIP-{year}-"
    last = (
        db.query(Order)
        .filter(Order.order_number.like(f"{prefix}%"))
        .order_by(Order.order_number.desc())
        .first()
    )
    if last:
        try:
            seq = int(last.order_number.rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = db.query(Order).count() + 1
    else:
        seq = 1
    return f"{prefix}{seq:03d}"


def _record_status(
    db: Session,
    order: Order,
    from_status: str | None,
    to_status: str,
    user: User | None,
    note: str | None = None,
) -> None:
    db.add(
        OrderStatusHistory(
            order_id=order.id,
            from_status=from_status,
            to_status=to_status,
            note=note,
            changed_by_user_id=user.id if user else None,
        )
    )


def _load_order(db: Session, order_id: int) -> Order:
    order = (
        db.query(Order)
        .options(
            joinedload(Order.lines),
            joinedload(Order.payments),
            joinedload(Order.status_history),
            joinedload(Order.customer),
        )
        .filter(Order.id == order_id)
        .first()
    )
    if not order:
        raise HTTPException(status_code=404, detail="Sipariş bulunamadı")
    return order


@router.get("/channels")
def list_channels(
    _: User = Depends(require_roles("admin", "satış", "üretim", "muhasebe")),
) -> list[str]:
    return list(ORDER_CHANNELS)


@router.get("/design-statuses")
def list_design_statuses(
    _: User = Depends(require_roles("admin", "satış", "üretim")),
) -> list[str]:
    return list(DESIGN_STATUSES)


@router.get("/statuses")
def list_statuses(
    _: User = Depends(require_roles("admin", "satış", "üretim")),
) -> list[str]:
    return list(ORDER_STATUSES)


@router.post("/bulk-status", response_model=BulkStatusResult)
def bulk_change_status(
    payload: BulkStatusChange,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış", "üretim")),
) -> BulkStatusResult:
    """Sipariş Merkezi toplu durum güncelleme (masaüstü siparis_durumunu_toplu_guncelle)."""
    updated = 0
    failed: list[dict] = []
    for oid in payload.ids:
        order = db.get(Order, oid)
        if not order:
            failed.append({"id": oid, "error": "bulunamadı"})
            continue
        if order.status == payload.status:
            continue
        old = order.status
        order.status = payload.status
        order.updated_at = datetime.utcnow()
        _record_status(db, order, old, payload.status, user, note=payload.note or "Toplu durum")
        updated += 1
    db.commit()
    write_audit(
        user_id=user.id,
        action="update",
        entity_type="order_bulk_status",
        entity_id=None,
        detail={"status": payload.status, "updated": updated, "ids": payload.ids},
    )
    return BulkStatusResult(updated=updated, failed=failed)


@router.get("/kanban", response_model=KanbanBoard)
def kanban_board(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim")),
) -> KanbanBoard:
    orders = (
        db.query(Order)
        .options(joinedload(Order.customer), joinedload(Order.payments))
        .order_by(Order.updated_at.desc())
        .all()
    )
    columns: list[KanbanColumn] = []
    for status_label in ORDER_STATUSES:
        items = [
            KanbanCard(
                id=o.id,
                order_number=o.order_number,
                customer_name=_customer_name(o),
                status=o.status,
                total_amount=float(o.total_amount or 0),
                remaining_amount=float(_remaining(o)),
                due_date=o.due_date,
                channel=getattr(o, "channel", None),
                design_status=getattr(o, "design_status", None),
            )
            for o in orders
            if o.status == status_label
        ]
        columns.append(KanbanColumn(key=status_label, label=status_label, items=items))
    return KanbanBoard(columns=columns)


@router.get("", response_model=list[OrderListItem])
def list_orders(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim", "muhasebe")),
    status_filter: str | None = Query(default=None, alias="status"),
    channel: str | None = Query(default=None),
    design_status: str | None = Query(default=None),
    delivery: str | None = Query(
        default=None,
        description="today|overdue|due|upcoming — filters by delivery_date or due_date",
    ),
    channels: str | None = Query(
        default=None,
        description="Comma-separated channels (e.g. mağaza,perakende)",
    ),
    q: str | None = Query(default=None),
    skip: int = 0,
    limit: int = 100,
) -> list[OrderListItem]:
    query = db.query(Order).options(joinedload(Order.customer), joinedload(Order.payments))
    if status_filter:
        if status_filter not in ORDER_STATUSES:
            raise HTTPException(status_code=400, detail="Geçersiz durum filtresi")
        query = query.filter(Order.status == status_filter)
    if channel:
        if channel not in ORDER_CHANNELS:
            raise HTTPException(status_code=400, detail="Geçersiz kanal filtresi")
        query = query.filter(Order.channel == channel)
    if channels:
        ch_list = [c.strip() for c in channels.split(",") if c.strip()]
        bad = [c for c in ch_list if c not in ORDER_CHANNELS]
        if bad:
            raise HTTPException(status_code=400, detail=f"Geçersiz kanal: {', '.join(bad)}")
        query = query.filter(Order.channel.in_(ch_list))
    if design_status:
        normalized = normalize_design_status(design_status)
        # Match both canonical and legacy stored values
        legacy = {
            "Bekliyor": ["bekliyor", "Bekliyor"],
            "Onaylandı": ["onaylandı", "onaylandi", "Onaylandı"],
            "Revizyon İstendi": ["revizyon", "Revizyon İstendi"],
            "Onay İstendi": ["Onay İstendi"],
            "Revize Edildi": ["Revize Edildi"],
            "İptal": ["İptal", "iptal"],
        }
        vals = legacy.get(normalized, [normalized])
        query = query.filter(Order.design_status.in_(vals))
    if delivery:
        today = date.today()
        # Prefer delivery_date, fall back to due_date in Python filter after fetch for SQLite safety
        candidates = query.order_by(Order.id.desc()).all()
        filtered: list[Order] = []
        for o in candidates:
            d = o.delivery_date or o.due_date
            if d is None:
                continue
            if delivery == "today" and d == today:
                filtered.append(o)
            elif delivery == "overdue" and d < today and o.status not in ("Teslim Edildi", "Sipariş İptali"):
                filtered.append(o)
            elif delivery == "due" and d >= today and o.status not in ("Teslim Edildi", "Sipariş İptali"):
                filtered.append(o)
            elif delivery == "upcoming" and today <= d <= (today + timedelta(days=7)) and o.status not in ("Teslim Edildi", "Sipariş İptali"):
                filtered.append(o)
            elif delivery == "all" and d is not None:
                filtered.append(o)
        return [_to_list_item(o) for o in filtered[skip : skip + limit]]
    if q:
        like = f"%{q}%"
        query = query.outerjoin(Customer).filter(
            (Order.order_number.ilike(like))
            | (Order.notes.ilike(like))
            | (Customer.name.ilike(like))
            | (Customer.company.ilike(like))
        )
    orders = query.order_by(Order.id.desc()).offset(skip).limit(limit).all()
    return [_to_list_item(o) for o in orders]




def _purge_order_ledger(db: Session, order: Order, user: User, *, restore_stock: bool) -> None:
    """Remove cari + kasa/banka + Payment rows for an order; optionally restore stock."""
    from app.models.customer import CariMovement
    from app.models.finance import CashMovement, BankMovement

    if restore_stock and order.status != "Sipariş İptali":
        _restore_stock_on_cancel(db, order, user)

    cari_rows = (
        db.query(CariMovement).filter(CariMovement.order_id == order.id).all()
    )
    cari_ids = [c.id for c in cari_rows]
    if cari_ids:
        db.query(CashMovement).filter(CashMovement.cari_movement_id.in_(cari_ids)).delete(
            synchronize_session=False
        )
        db.query(BankMovement).filter(BankMovement.cari_movement_id.in_(cari_ids)).delete(
            synchronize_session=False
        )
        for c in cari_rows:
            db.delete(c)

    # Legacy note-matched finance (kapora without cari_movement_id)
    onum = (order.order_number or "").strip()
    if onum:
        for m in db.query(CashMovement).filter(CashMovement.note.ilike(f"%{onum}%")).all():
            db.delete(m)
        for m in db.query(BankMovement).filter(BankMovement.note.ilike(f"%{onum}%")).all():
            db.delete(m)

    for p in list(order.payments or []):
        db.delete(p)


def _line_warehouse(line, product) -> str:
    """Satırın deposu: satırda seçildiyse o, yoksa ürünün kendi deposu (eski kayıtlar)."""
    from app.services.warehouse_stock import clean_warehouse, product_home_warehouse

    return clean_warehouse(getattr(line, "warehouse", None)) or product_home_warehouse(product)


def _stock_effect_map(db: Session, order: Order) -> dict[tuple[int, int | None, str], int]:
    """Satırların stok etkisi: (ürün, varyant|None, depo) → adet. _apply_sale_side_effects ile aynı kurallar."""
    from app.models.product import Product, ProductVariant

    out: dict[tuple[int, int | None], int] = {}
    for line in order.lines or []:
        if not line.product_id:
            continue
        product = db.get(Product, line.product_id)
        if not product:
            continue
        if (getattr(product, "product_type", None) or "stoklu") == "hizmet":
            continue
        qty = int(line.quantity or 0)
        if qty <= 0:
            continue
        vid = None
        if line.variant_id:
            variant = db.get(ProductVariant, line.variant_id)
            if not variant or variant.product_id != product.id:
                continue
            vid = variant.id
        key = (product.id, vid, _line_warehouse(line, product))
        out[key] = out.get(key, 0) + qty
    return out


def _apply_stock_delta(
    db: Session,
    order: Order,
    user: User,
    old_map: dict[tuple[int, int | None, str], int],
    new_map: dict[tuple[int, int | None, str], int],
    *,
    mov_date: date | None = None,
    reason: str = "sale_edit",
) -> int:
    """Satış düzenlemesinde stok farkını tek hareketle yazar.

    Eskiden düzenleme her seferinde 'İptal iade' + yeni 'Satış' hareketi üretiyordu; ürün
    stok geçmişinde satışlar çift görünüyordu. Artık değişmeyen satır için hareket yok,
    adet/varyant değiştiyse yalnızca fark yazılır."""
    from app.models.product import Product, ProductVariant, StockMovement

    written = 0
    stamp = datetime.combine(mov_date, datetime.utcnow().time()) if mov_date else datetime.utcnow()
    label = "Satış iptali" if reason == "sale_cancel" else "Satış düzenleme"
    from app.services.warehouse_stock import adjust_warehouse_balance

    for key in sorted(set(old_map) | set(new_map), key=lambda k: (k[0], k[1] or 0, k[2])):
        delta = int(new_map.get(key, 0)) - int(old_map.get(key, 0))  # >0 → daha çok satıldı → stok↓
        if delta == 0:
            continue
        pid, vid, wh = key
        product = db.get(Product, pid)
        if not product:
            continue
        variant = db.get(ProductVariant, vid) if vid else None
        target = variant if variant is not None else product
        before = int(target.stock_qty or 0)
        adjust_warehouse_balance(db, product, variant, wh, -delta, aggregate_before=before)
        after = before - delta
        target.stock_qty = after
        db.add(
            StockMovement(
                product_id=pid,
                variant_id=variant.id if variant else None,
                direction="decrease" if delta > 0 else "increase",
                quantity=abs(delta),
                qty_before=before,
                qty_after=after,
                reason=reason,
                note=_sale_stock_note(order, label),
                warehouse=wh,
                created_by_user_id=user.id,
                created_at=stamp,
            )
        )
        written += 1
        try:
            from app.api.routers.products import _sync_product_stock

            _sync_product_stock(product)
        except Exception:
            if product.variants:
                product.stock_qty = sum(int(v.stock_qty or 0) for v in product.variants)
    return written


def _apply_sale_side_effects(
    db: Session, order: Order, user: User, mov_date: date | None = None, *, stock: bool = True
) -> None:
    """Stok düşümü (stoklu varyant/ürün) + cari satış hareketi."""
    from datetime import date as date_cls
    from app.models.customer import CariMovement
    from app.models.product import Product, ProductVariant, StockMovement
    from app.services.warehouse_stock import adjust_warehouse_balance

    mov_date = mov_date or date_cls.today()

    # 1) Stok
    for line in (order.lines if stock else []):
        if not line.product_id:
            continue
        product = db.get(Product, line.product_id)
        if not product:
            continue
        ptype = getattr(product, "product_type", None) or "stoklu"
        if ptype == "hizmet":
            continue
        qty = int(line.quantity or 0)
        if qty <= 0:
            continue
        variant = None
        if line.variant_id:
            variant = db.get(ProductVariant, line.variant_id)
            if not variant or variant.product_id != product.id:
                continue
            before = int(variant.stock_qty or 0)
            adjust_warehouse_balance(db, product, variant, line_wh := _line_warehouse(line, product), -qty, aggregate_before=before)
            after = before - qty  # masaüstü: eksiye düşebilir
            variant.stock_qty = after
        else:
            # varyantlı üründe varyantsız satır: ürün stokundan düş
            before = int(product.stock_qty or 0)
            adjust_warehouse_balance(db, product, None, line_wh := _line_warehouse(line, product), -qty, aggregate_before=before)
            after = before - qty
            product.stock_qty = after
        stock_at = datetime.combine(mov_date, datetime.utcnow().time())
        db.add(
            StockMovement(
                product_id=product.id,
                variant_id=variant.id if variant else None,
                direction="decrease",
                quantity=qty,
                qty_before=before,
                qty_after=after,
                reason="sale",
                note=_sale_stock_note(order, "Satış"),
                warehouse=line_wh,
                created_by_user_id=user.id,
                created_at=stock_at,
            )
        )
        # sync product total if helper exists
        try:
            from app.api.routers.products import _sync_product_stock
            _sync_product_stock(product)
        except Exception:
            if product.variants:
                product.stock_qty = sum(int(v.stock_qty or 0) for v in product.variants)

    # 2) Cari satış (borç)
    if order.customer_id and order.total_amount and order.total_amount > 0:
        db.add(
            CariMovement(
                customer_id=order.customer_id,
                movement_type="sale",
                debit=order.total_amount,
                credit=Decimal("0"),
                movement_date=mov_date,
                order_id=order.id,
                note=f"Satış {order.order_number}",
            )
        )




def _restore_stock_on_cancel(db: Session, order: Order, user: User) -> None:
    """İptalde stok iadesi (direkt satış / perakende) — satışın düşüldüğü depoya geri eklenir."""
    from app.models.product import Product, ProductVariant, StockMovement
    from app.services.warehouse_stock import adjust_warehouse_balance

    for line in order.lines:
        if not line.product_id:
            continue
        product = db.get(Product, line.product_id)
        if not product:
            continue
        ptype = getattr(product, "product_type", None) or "stoklu"
        if ptype == "hizmet":
            continue
        qty = int(line.quantity or 0)
        if qty <= 0:
            continue
        variant = None
        line_wh = _line_warehouse(line, product)
        if line.variant_id:
            variant = db.get(ProductVariant, line.variant_id)
            if not variant or variant.product_id != product.id:
                continue
            before = int(variant.stock_qty or 0)
            adjust_warehouse_balance(db, product, variant, line_wh, qty, aggregate_before=before)
            after = before + qty
            variant.stock_qty = after
        else:
            before = int(product.stock_qty or 0)
            adjust_warehouse_balance(db, product, None, line_wh, qty, aggregate_before=before)
            after = before + qty
            product.stock_qty = after
        db.add(
            StockMovement(
                product_id=product.id,
                variant_id=variant.id if variant else None,
                direction="increase",
                quantity=qty,
                qty_before=before,
                qty_after=after,
                reason="sale_cancel",
                note=_sale_stock_note(order, "İptal iade"),
                warehouse=line_wh,
                created_by_user_id=user.id,
            )
        )
        try:
            from app.api.routers.products import _sync_product_stock
            _sync_product_stock(product)
        except Exception:
            if product.variants:
                product.stock_qty = sum(int(v.stock_qty or 0) for v in product.variants)


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)

def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış")),
) -> OrderOut:
    if payload.customer_id is not None and not db.get(Customer, payload.customer_id):
        raise HTTPException(status_code=400, detail="Müşteri bulunamadı")

    order_number = (payload.order_number or "").strip() or _next_order_number(db)
    if db.query(Order).filter(Order.order_number == order_number).first():
        raise HTTPException(status_code=400, detail="Sipariş numarası zaten kullanılıyor")

    order = Order(
        order_number=order_number,
        customer_id=payload.customer_id,
        status=payload.status or DEFAULT_ORDER_STATUS,
        notes=payload.notes,
        due_date=payload.due_date,
        delivery_date=getattr(payload, "delivery_date", None),
        channel=getattr(payload, "channel", None) or "mağaza",
        design_status=normalize_design_status(getattr(payload, "design_status", None) or DEFAULT_DESIGN_STATUS),
        design_notes=getattr(payload, "design_notes", None),
        design_approved_at=getattr(payload, "design_approved_at", None),
        design_whatsapp_at=getattr(payload, "design_whatsapp_at", None),
        deposit_amount=_dec(payload.deposit_amount),
        discount_type="amount",
        discount_value=Decimal("0"),
        discount_amount=Decimal("0"),
        total_amount=Decimal("0"),
    )
    _apply_discount_input(
        order,
        {
            "discount_type": payload.discount_type,
            "discount_value": payload.discount_value,
            "discount_amount": payload.discount_amount,
        },
    )
    db.add(order)
    db.flush()
    _replace_lines(order, payload.lines)
    # Bedelsiz: açıkça işaretlendiyse (veya ürünlü satışın toplamı 0 TL ise) fiyatlar 0, ödeme yok
    order.is_free = bool(getattr(payload, "is_free", False)) or (
        bool(order.lines) and _dec(order.total_amount) <= 0
    )
    if order.is_free:
        _zero_order_prices(order)
        order.deposit_amount = Decimal("0")

    # İşlem tarihi: explicit movement_date, else delivery_date, else bugün (geçmiş/gelecek serbest)
    from datetime import date as date_cls
    mov_date = (
        getattr(payload, "movement_date", None)
        or getattr(payload, "delivery_date", None)
        or date_cls.today()
    )
    # Sipariş listesi created_at gösterir — işlem tarihini siparişe yaz (geçmiş satış görünsün)
    order.created_at = datetime.combine(mov_date, datetime.utcnow().time())
    # Explicit işlem tarihi varsa fatura/teslim kaydı da ona bağlansın
    if getattr(payload, "movement_date", None):
        if not order.due_date:
            order.due_date = mov_date
        if order.status == "Teslim Edildi" or (payload.status or "") == "Teslim Edildi":
            order.delivery_date = mov_date

    _apply_sale_side_effects(db, order, user, mov_date=mov_date)

    # Kapora / split deposit — only when explicit payment amount > 0.
    # Unpaid (veresiye / unpaid invoice): cari sale debit + stock only; do NOT touch kasa/banka.
    # Direkt satış channels (perakende / yeni-kayıtlı müşteri) are always Teslim Edildi (satış faturası).
    from app.services.split_payments import lines_total, normalize_payment_lines, post_finance_lines

    deposit_lines = normalize_payment_lines(payments=getattr(payload, "payments", None))
    if deposit_lines:
        dep_total = lines_total(deposit_lines)
        if order.deposit_amount <= 0:
            order.deposit_amount = dep_total
    elif order.deposit_amount and order.deposit_amount > 0:
        deposit_lines = normalize_payment_lines(
            amount=order.deposit_amount,
            finance_method="cash",
            method="kapora",
        )
    else:
        deposit_lines = []

    # Drop any zero/empty lines; unpaid sales must not invent cash movements.
    deposit_lines = [ln for ln in (deposit_lines or []) if _dec(ln.get("amount")) > 0]
    if order.is_free:
        # Bedelsiz satışta tahsilat olmaz → kasa/banka/cari ödeme hareketi yok
        deposit_lines = []
        order.deposit_amount = Decimal("0")
    dep_paid = lines_total(deposit_lines) if deposit_lines else Decimal("0")
    if dep_paid <= 0:
        deposit_lines = []
        order.deposit_amount = Decimal("0")
    elif order.deposit_amount <= 0:
        order.deposit_amount = dep_paid

    if deposit_lines and dep_paid > 0:
        from app.utils.sale_payment_note import order_payment_finance_note

        # Kapora only for partial prepayment; full peşin / invoice payment → Satış tahsilatı
        note = order_payment_finance_note(
            order.order_number,
            total=_dec(order.total_amount),
            paid=dep_paid,
        )
        for idx, line in enumerate(deposit_lines, start=1):
            line_note = note if len(deposit_lines) == 1 else f"{note} ({idx}/{len(deposit_lines)})"
            # method = payment channel; "kapora" only as legacy label for partial deposits
            if line.get("bank_account_id"):
                default_method = "eft"
            elif note.startswith("Kapora"):
                default_method = "kapora"
            else:
                default_method = "nakit"
            method = line.get("method") or default_method
            paid_at = datetime.combine(mov_date, datetime.utcnow().time())
            db.add(
                Payment(
                    order_id=order.id,
                    amount=line["amount"],
                    method=str(method)[:50],
                    status="tamamlandi",
                    notes=line_note,
                    paid_at=paid_at,
                )
            )
            cari_id = None
            if order.customer_id:
                from app.models.customer import CariMovement

                cari = CariMovement(
                    customer_id=order.customer_id,
                    movement_type="payment",
                    debit=Decimal("0"),
                    credit=line["amount"],
                    movement_date=mov_date,
                    order_id=order.id,
                    note=line_note,
                )
                db.add(cari)
                db.flush()
                cari_id = cari.id
            # One finance movement per deposit line (linked to cari when present)
            post_finance_lines(
                db,
                [line],
                direction="in",
                mov_date=mov_date,
                note=line_note,
                customer_id=order.customer_id,
                cari_movement_id=cari_id,
                created_by_user_id=user.id,
                require_account=False,
            )

    # Delivered sale leaves the open order / design workflow.
    # Paid (kapora) → Teslim Edildi. Invoice-direct channels (perakende / müşteri satış)
    # always Teslim Edildi whether paid or unpaid (cari borç only when unpaid).
    # Workshop Sipariş Alındı (e.g. mağaza / internet via Sipariş Merkezi) is untouched.
    paid = bool(deposit_lines) and dep_paid > 0
    ch = (order.channel or "").strip()
    is_invoice_direct = ch in INVOICE_DIRECT_CHANNELS
    if order.status != "Sipariş İptali":
        if paid or is_invoice_direct:
            if order.status != "Teslim Edildi":
                order.status = "Teslim Edildi"
    delivered = order.status == "Teslim Edildi"
    if delivered:
        if (order.design_status or DEFAULT_DESIGN_STATUS) in (
            DEFAULT_DESIGN_STATUS,
            "Bekliyor",
            "Onay İstendi",
        ):
            order.design_status = "Onaylandı"
        if not order.delivery_date:
            order.delivery_date = mov_date
        if not order.design_approved_at:
            order.design_approved_at = datetime.utcnow()

    _record_status(db, order, None, order.status, user, note="Sipariş oluşturuldu")
    db.commit()
    write_audit(
        user_id=user.id,
        action="create",
        entity_type="order",
        entity_id=order.id,
        detail={
            "order_number": order.order_number,
            "paid_instant": bool(paid),
            "status": order.status,
        },
    )
    return _to_out(_load_order(db, order.id))


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim", "muhasebe")),
) -> OrderOut:
    return _to_out(_load_order(db, order_id))


def _snapshot_order_payments(db: Session, order: Order) -> list[dict]:
    """Capture Payment rows + linked kasa/banka account ids before purge."""
    from app.models.customer import CariMovement
    from app.models.finance import BankMovement, CashMovement

    snaps: list[dict] = []
    used_cash: set[int] = set()
    used_bank: set[int] = set()
    onum = (order.order_number or "").strip()
    for p in list(order.payments or []):
        if getattr(p, "cari_movement_id", None) is not None:
            # Müşteri tahsilatı eşleştirmesi — kendi kasa/cari hareketi yok; ayrıca geri yazılır
            continue
        cash_id = None
        bank_id = None
        amt = _dec(p.amount)
        # Prefer finance row linked via matching cari payment on this order
        if order.customer_id and amt > 0:
            cari_pays = (
                db.query(CariMovement)
                .filter(
                    CariMovement.order_id == order.id,
                    CariMovement.movement_type.in_(("payment", "deposit")),
                )
                .all()
            )
            for cm in cari_pays:
                if abs(_dec(cm.credit) - amt) > Decimal("0.02"):
                    continue
                cash = (
                    db.query(CashMovement)
                    .filter(CashMovement.cari_movement_id == cm.id)
                    .first()
                )
                bank = (
                    db.query(BankMovement)
                    .filter(BankMovement.cari_movement_id == cm.id)
                    .first()
                )
                if cash:
                    cash_id = cash.cash_register_id
                if bank:
                    bank_id = bank.bank_account_id
                if cash_id or bank_id:
                    break
        if not cash_id and not bank_id and onum and amt > 0:
            # Müşterisiz (perakende) satış: kasa/banka hareketi not ile bağlı — hesabı koru
            # (eskiden düzenleme EFT/POS tahsilatını kasaya taşıyordu).
            for cm in (
                db.query(CashMovement)
                .filter(CashMovement.note.ilike(f"%{onum}%"), CashMovement.movement_type == "tahsilat")
                .order_by(CashMovement.id.asc())
                .all()
            ):
                if cm.id in used_cash or abs(_dec(cm.amount) - amt) > Decimal("0.02"):
                    continue
                used_cash.add(cm.id)
                cash_id = cm.cash_register_id
                break
            if not cash_id:
                for bm in (
                    db.query(BankMovement)
                    .filter(BankMovement.note.ilike(f"%{onum}%"), BankMovement.movement_type == "deposit")
                    .order_by(BankMovement.id.asc())
                    .all()
                ):
                    if bm.id in used_bank or abs(_dec(bm.amount) - amt) > Decimal("0.02"):
                        continue
                    used_bank.add(bm.id)
                    bank_id = bm.bank_account_id
                    break
        snaps.append(
            {
                "amount": amt,
                "method": (p.method or "nakit")[:50],
                "notes": p.notes,
                "paid_at": p.paid_at,
                "cash_register_id": cash_id,
                "bank_account_id": bank_id,
            }
        )
    return snaps


def _repost_order_payments(
    db: Session,
    order: Order,
    user: User,
    snaps: list[dict],
    *,
    mov_date: date,
) -> None:
    """Re-create Payment + cari credit + kasa/banka after cascade purge."""
    from app.models.customer import CariMovement
    from app.services.split_payments import normalize_payment_lines, post_finance_lines
    from app.utils.sale_payment_note import order_payment_finance_note

    if not snaps:
        order.deposit_amount = Decimal("0")
        return

    total_paid = sum((s["amount"] for s in snaps), Decimal("0"))
    order.deposit_amount = total_paid
    base_note = order_payment_finance_note(
        order.order_number,
        total=_dec(order.total_amount),
        paid=total_paid,
    )
    for idx, snap in enumerate(snaps, start=1):
        amt = snap["amount"]
        if amt <= 0:
            continue
        line_note = (
            snap.get("notes")
            or (base_note if len(snaps) == 1 else f"{base_note} ({idx}/{len(snaps)})")
        )
        # Refresh Kapora↔Tahsilat label after total may have changed
        if isinstance(line_note, str) and (
            line_note.startswith("Kapora ") or line_note.startswith("Satış tahsilatı ")
        ):
            line_note = (
                base_note if len(snaps) == 1 else f"{base_note} ({idx}/{len(snaps)})"
            )
        method = snap.get("method") or "nakit"
        paid_at = snap.get("paid_at") or datetime.combine(mov_date, datetime.utcnow().time())
        db.add(
            Payment(
                order_id=order.id,
                amount=amt,
                method=str(method)[:50],
                status="tamamlandi",
                notes=line_note,
                paid_at=paid_at,
            )
        )
        cari_id = None
        if order.customer_id:
            cari = CariMovement(
                customer_id=order.customer_id,
                movement_type="payment",
                debit=Decimal("0"),
                credit=amt,
                movement_date=mov_date,
                order_id=order.id,
                note=line_note,
            )
            db.add(cari)
            db.flush()
            cari_id = cari.id
        fin = normalize_payment_lines(
            amount=amt,
            finance_method="bank" if snap.get("bank_account_id") else "cash",
            cash_register_id=snap.get("cash_register_id"),
            bank_account_id=snap.get("bank_account_id"),
            method=method,
        )
        if fin:
            post_finance_lines(
                db,
                fin,
                direction="in",
                mov_date=mov_date,
                note=line_note,
                customer_id=order.customer_id,
                cari_movement_id=cari_id,
                created_by_user_id=user.id,
                require_account=False,
            )


@router.put("/{order_id}", response_model=OrderOut)
def update_order(
    order_id: int,
    payload: OrderUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış")),
) -> OrderOut:
    """Update order; when lines/discount/customer/deposit change on an active sale,
    purge stock+cari+kasa and re-apply so balances stay correct."""
    order = _load_order(db, order_id)
    data = payload.model_dump(exclude_unset=True)
    lines = data.pop("lines", None)
    new_status = data.pop("status", None)
    disc_in = {k: data.pop(k) for k in ("discount_type", "discount_value", "discount_amount") if k in data}
    disc_in = {k: v for k, v in disc_in.items() if v is not None}

    if order.status == "Sipariş İptali" and (lines is not None or disc_in):
        raise HTTPException(
            status_code=400,
            detail="İptal edilmiş siparişte satır/iskonto düzenlenemez",
        )

    if "customer_id" in data and data["customer_id"] is not None:
        if not db.get(Customer, data["customer_id"]):
            raise HTTPException(status_code=400, detail="Müşteri bulunamadı")

    if "order_number" in data and data["order_number"]:
        clash = (
            db.query(Order)
            .filter(Order.order_number == data["order_number"], Order.id != order.id)
            .first()
        )
        if clash:
            raise HTTPException(status_code=400, detail="Sipariş numarası zaten kullanılıyor")

    free_in = data.pop("is_free", None)
    needs_cascade = order.status != "Sipariş İptali" and (
        lines is not None
        or bool(disc_in)
        or "customer_id" in data
        or "deposit_amount" in data
        or free_in is not None
    )

    orig_customer_id = order.customer_id
    payment_snaps: list[dict] = []
    alloc_snaps: list[dict] = []
    old_stock: dict[tuple[int, int | None], int] = {}
    if needs_cascade:
        payment_snaps = _snapshot_order_payments(db, order)
        alloc_snaps = [
            {
                "amount": _dec(p.amount),
                "method": p.method,
                "notes": p.notes,
                "paid_at": p.paid_at,
                "cari_movement_id": p.cari_movement_id,
            }
            for p in (order.payments or [])
            if getattr(p, "cari_movement_id", None) is not None
        ]
        old_stock = _stock_effect_map(db, order)
        # If deposit_amount explicitly set and no payment rows, keep deposit intent
        if not payment_snaps and "deposit_amount" in data and _dec(data.get("deposit_amount")) > 0:
            payment_snaps = [
                {
                    "amount": _dec(data["deposit_amount"]),
                    "method": "nakit",
                    "notes": None,
                    "paid_at": None,
                    "cash_register_id": None,
                    "bank_account_id": None,
                }
            ]
        # Stok iade/yeniden düşüm yerine fark yazılır (aşağıda) → geçmişte çift satış görünmez
        _purge_order_ledger(db, order, user, restore_stock=False)
        db.flush()

    for key, value in data.items():
        setattr(order, key, value)
    if disc_in:
        _apply_discount_input(order, disc_in)

    if lines is not None:
        if len(lines) == 0:
            raise HTTPException(status_code=400, detail="En az bir satır gerekli")

        class _Line:
            def __init__(self, d: dict):
                self._d = d

            def model_dump(self):
                return self._d

        # exclude_unset: depo gönderilmediyse önceki satırın deposu korunur
        _replace_lines(
            order,
            [_Line(l.model_dump(exclude_unset=True)) for l in (payload.lines or [])],
        )
    elif disc_in:
        _recompute_total(order)

    # Bedelsiz bayrağı: açıkça gönderildiyse o; gönderilmediyse mevcut bayrak korunur.
    # Ürünlü satışın toplamı 0 TL ise bedelsiz sayılır.
    zero_total = bool(order.lines) and _dec(order.total_amount) <= 0
    if free_in is not None:
        order.is_free = bool(free_in) or zero_total
    elif lines is not None or disc_in:
        # Satır/iskonto yeniden gönderildi: toplam fiyatlara göre (0 TL → bedelsiz)
        order.is_free = zero_total
    elif zero_total and order.status != "Sipariş İptali":
        order.is_free = True
    if order.is_free and not zero_total:
        _zero_order_prices(order)
    if order.is_free:
        order.deposit_amount = Decimal("0")

    if new_status is not None and new_status != order.status:
        old = order.status
        order.status = new_status
        _record_status(db, order, old, new_status, user, note="Sipariş güncelleme")

    if needs_cascade and order.status == "Sipariş İptali":
        # Düzenleme ile iptal: satılan stok geri gelir
        db.flush()
        _apply_stock_delta(db, order, user, old_stock, {}, reason="sale_cancel")
    if needs_cascade and order.status != "Sipariş İptali":
        mov_date = (
            order.delivery_date
            or order.due_date
            or (order.created_at.date() if order.created_at else date.today())
        )
        db.flush()
        db.refresh(order)
        _apply_stock_delta(db, order, user, old_stock, _stock_effect_map(db, order))
        _apply_sale_side_effects(db, order, user, mov_date=mov_date, stock=False)
        if order.is_free:
            # Bedelsiz: önceki tahsilatlar geri yazılmaz (ledger zaten temizlendi)
            payment_snaps = []
            alloc_snaps = []
        _repost_order_payments(db, order, user, payment_snaps, mov_date=mov_date)
        if alloc_snaps and order.customer_id and order.customer_id == orig_customer_id:
            from app.services.payment_allocation import reapply_allocations

            reapply_allocations(db, order, alloc_snaps)
        # Invoice-direct / paid → keep Teslim Edildi
        ch = (order.channel or "").strip()
        paid = _dec(order.deposit_amount) > 0 or bool(order.payments)
        if paid or ch in INVOICE_DIRECT_CHANNELS:
            if order.status != "Teslim Edildi":
                old = order.status
                order.status = "Teslim Edildi"
                _record_status(db, order, old, "Teslim Edildi", user, note="Satış güncelleme")
            if not order.delivery_date:
                order.delivery_date = mov_date

    order.updated_at = datetime.utcnow()
    db.commit()
    write_audit(
        user_id=user.id,
        action="update",
        entity_type="order",
        entity_id=order.id,
        detail={
            "order_number": order.order_number,
            "cascade": needs_cascade,
        },
    )
    return _to_out(_load_order(db, order.id))


@router.patch("/{order_id}/status", response_model=OrderOut)
def change_status(
    order_id: int,
    payload: OrderStatusChange,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış", "üretim")),
) -> OrderOut:
    order = _load_order(db, order_id)
    if payload.status == order.status:
        return _to_out(order)
    # Soft cancel validation: allow cancel from any non-delivered; allow reopen from cancel
    if order.status == "Teslim Edildi" and payload.status not in ORDER_STATUSES:
        raise HTTPException(status_code=400, detail="Geçersiz durum geçişi")
    old = order.status
    order.status = payload.status
    order.updated_at = datetime.utcnow()
    _record_status(db, order, old, payload.status, user, note=payload.note)
    db.commit()
    return _to_out(_load_order(db, order.id))


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_order(
    order_id: int,
    soft: bool = Query(default=True, description="True: reverse ledger + Sipariş İptali; False: hard delete"),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış")),
) -> None:
    order = _load_order(db, order_id)
    number = order.order_number
    if soft:
        if order.status != "Sipariş İptali":
            old = order.status
            _purge_order_ledger(db, order, user, restore_stock=True)
            order.status = "Sipariş İptali"
            order.updated_at = datetime.utcnow()
            _record_status(db, order, old, "Sipariş İptali", user, note="Satış iptali · cari/kasa ters")
            db.commit()
            write_audit(
                user_id=user.id,
                action="delete",
                entity_type="order",
                entity_id=order.id,
                detail={"soft": True, "order_number": number, "ledger_purged": True},
            )
        return
    # Hard delete: satış may purge (customer panel); still reverses stock/ledger first
    from app.models.customer import CariMovement

    for cm in db.query(CariMovement).filter(CariMovement.order_id == order.id).all():
        note = cm.note or ""
        if "BH_IMPORT:" in note:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="BizimHesap aktarım kayıtları silinemez",
            )
    _purge_order_ledger(db, order, user, restore_stock=order.status != "Sipariş İptali")
    db.delete(order)
    db.commit()
    write_audit(
        user_id=user.id,
        action="delete",
        entity_type="order",
        entity_id=order_id,
        detail={"soft": False, "order_number": number, "ledger_purged": True},
    )




@router.get("/{order_id}/timeline")
def order_timeline(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim", "muhasebe")),
) -> dict:
    """Status history + payments + design file events for yaşam çizgisi."""
    order = _load_order(db, order_id)
    events: list[dict] = []
    events.append(
        {
            "type": "created",
            "at": order.created_at.isoformat() if order.created_at else None,
            "label": "Sipariş oluşturuldu",
            "detail": order.order_number,
        }
    )
    for h in order.status_history or []:
        events.append(
            {
                "type": "status",
                "at": h.created_at.isoformat() if h.created_at else None,
                "label": f"{h.from_status or '—'} → {h.to_status}",
                "detail": h.note,
                "from_status": h.from_status,
                "to_status": h.to_status,
            }
        )
    for p in order.payments or []:
        events.append(
            {
                "type": "payment",
                "at": p.paid_at.isoformat() if p.paid_at else None,
                "label": f"Ödeme {p.amount} ({p.method})",
                "detail": p.notes,
                "amount": float(p.amount or 0),
                "method": p.method,
            }
        )
    files = (
        db.query(OrderDesignFile)
        .filter(OrderDesignFile.order_id == order_id)
        .order_by(OrderDesignFile.id.asc())
        .all()
    )
    for f in files:
        events.append(
            {
                "type": "design",
                "at": f.created_at.isoformat() if getattr(f, "created_at", None) else None,
                "label": f"Tasarım: {f.original_filename}",
                "detail": f.content_type,
                "file_id": f.id,
            }
        )
    if order.design_status:
        events.append(
            {
                "type": "design_status",
                "at": order.updated_at.isoformat() if order.updated_at else None,
                "label": f"Tasarım durumu: {order.design_status}",
                "detail": order.design_notes,
            }
        )
    events.sort(key=lambda e: e.get("at") or "")
    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "events": events,
    }

@router.get("/{order_id}/invoice-pdf")
def sale_invoice_pdf(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "muhasebe")),
):
    """Satış belgesi: satır KDV + fatura altı toplamlar (KDV dahil genel toplam)."""
    from fastapi.responses import Response
    from app.models.settings_model import AppSetting
    from app.services.pdf import build_sale_invoice_pdf

    order = _load_order(db, order_id)
    rows = {s.key: (s.value or "") for s in db.query(AppSetting).all()}
    settings = {
        "company_name": rows.get("company_name", "Baykuş Baskı"),
        "phone": rows.get("phone", ""),
        "email": rows.get("email", rows.get("company_email", "")),
        "address": rows.get("address", rows.get("adres", "")),
        "logo_dosyasi": rows.get("logo_dosyasi", ""),
        "form_logo_dosyasi": rows.get("form_logo_dosyasi", ""),
        "pdf_alt_baslik": rows.get("pdf_alt_baslik", "Kişiye ve Kuruma Özel Baskı Hizmetleri"),
        "web_adresi": rows.get("web_adresi", "www.baykusbaski.com"),
    }
    pdf_bytes = build_sale_invoice_pdf(order, settings)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{order.order_number}-satis-belgesi.pdf"'},
    )


@router.get("/{order_id}/work-order-pdf")
def work_order_pdf(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim", "muhasebe")),
):
    from fastapi.responses import Response
    from app.models.settings_model import AppSetting
    from app.services.pdf import build_work_order_pdf

    order = _load_order(db, order_id)
    rows = {s.key: (s.value or "") for s in db.query(AppSetting).all()}
    settings = {
        "company_name": rows.get("company_name", "Baykuş Baskı"),
        "phone": rows.get("phone", ""),
        "email": rows.get("email", rows.get("company_email", "")),
        "address": rows.get("address", rows.get("adres", "")),
        "logo_dosyasi": rows.get("logo_dosyasi", ""),
        "form_logo_dosyasi": rows.get("form_logo_dosyasi", ""),
        "pdf_alt_baslik": rows.get("pdf_alt_baslik", "Kişiye ve Kuruma Özel Baskı Hizmetleri"),
        "web_adresi": rows.get("web_adresi", "www.baykusbaski.com"),
    }
    pdf_bytes = build_work_order_pdf(order, settings)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{order.order_number}-is-emri.pdf"'},
    )





@router.post("/{order_id}/payments", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_payment(
    order_id: int,
    payload: PaymentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış", "muhasebe")),
) -> OrderOut:
    from app.services.split_payments import lines_total, normalize_payment_lines, post_finance_lines

    order = _load_order(db, order_id)
    if _is_free(order):
        raise HTTPException(status_code=400, detail="Bedelsiz (0 TL) satışa tahsilat girilemez")
    note = payload.notes or f"Sipariş tahsilatı {order.order_number}"
    mov_date = (payload.paid_at or datetime.utcnow()).date()
    paid_at = payload.paid_at or datetime.utcnow()

    lines = normalize_payment_lines(
        payments=payload.payments,
        amount=payload.amount,
        finance_method=payload.finance_method,
        cash_register_id=payload.cash_register_id,
        bank_account_id=payload.bank_account_id,
        method=payload.method,
    )
    # When finance not requested and no payments[], still create single Payment from amount
    if not lines and payload.amount:
        lines = [{"amount": _dec(payload.amount), "cash_register_id": None, "bank_account_id": None, "method": payload.method}]

    amount = lines_total(lines) if lines else _dec(payload.amount)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Tutar 0 dan büyük olmalı")

    last_payment = None
    for idx, line in enumerate(lines, start=1):
        line_note = note if len(lines) == 1 else f"{note} ({idx}/{len(lines)})"
        raw_method = (line.get("method") or "").strip().lower()
        if line.get("bank_account_id"):
            method = "eft" if raw_method in ("", "nakit", "cash", "çoklu", "coklu") else (line.get("method") or "eft")
        elif line.get("cash_register_id") is not None:
            method = "nakit" if raw_method in ("", "eft", "bank", "banka", "çoklu", "coklu") else (line.get("method") or "nakit")
        else:
            method = line.get("method") or payload.method or "nakit"
        payment = Payment(
            order_id=order.id,
            amount=line["amount"],
            method=str(method)[:50],
            status="tamamlandi",
            paid_at=paid_at,
            notes=line_note,
        )
        db.add(payment)
        db.flush()
        last_payment = payment

        if payload.post_to_cari and order.customer_id:
            from app.models.customer import CariMovement

            db.add(
                CariMovement(
                    customer_id=order.customer_id,
                    movement_type="payment",
                    debit=Decimal("0"),
                    credit=line["amount"],
                    movement_date=mov_date,
                    order_id=order.id,
                    note=line_note,
                )
            )

    if payload.post_to_finance:
        fin_lines = lines
        if not payload.payments:
            fin_lines = normalize_payment_lines(
                amount=amount,
                finance_method=payload.finance_method or ("bank" if payload.bank_account_id else "cash"),
                cash_register_id=payload.cash_register_id,
                bank_account_id=payload.bank_account_id,
                method=payload.method,
            )
        # Post even when only cash_register_id / bank_account_id set (no finance_method)
        post_finance_lines(
            db,
            fin_lines,
            direction="in",
            mov_date=mov_date,
            note=note,
            customer_id=order.customer_id,
            created_by_user_id=user.id,
            require_account=False,
        )

    order.updated_at = datetime.utcnow()
    db.commit()
    write_audit(
        user_id=user.id,
        action="create",
        entity_type="order_payment",
        entity_id=last_payment.id if last_payment else order.id,
        detail={"order_id": order.id, "amount": float(amount), "lines": len(lines)},
    )
    return _to_out(_load_order(db, order.id))



@router.patch("/{order_id}/design", response_model=OrderOut)
def update_design_approval(
    order_id: int,
    payload: DesignApprovalUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış", "üretim")),
) -> OrderOut:
    """Tasarım Onay Akışı — status / notes / dates / WhatsApp timestamp."""
    order = _load_order(db, order_id)
    data = payload.model_dump(exclude_unset=True)
    mark_wa = data.pop("mark_whatsapp_sent", False)
    if "design_status" in data and data["design_status"] is not None:
        order.design_status = data["design_status"]
        if data["design_status"] == "Onaylandı" and not data.get("design_approved_at") and not order.design_approved_at:
            order.design_approved_at = datetime.utcnow()
    if "design_notes" in data:
        order.design_notes = data["design_notes"]
    if "design_approved_at" in data:
        order.design_approved_at = data["design_approved_at"]
    if "design_whatsapp_at" in data:
        order.design_whatsapp_at = data["design_whatsapp_at"]
    if mark_wa:
        order.design_whatsapp_at = datetime.utcnow()
        # Auto-advance Bekliyor/Revize Edildi → Onay İstendi (desktop behaviour)
        if normalize_design_status(order.design_status) in ("Bekliyor", "Revize Edildi", ""):
            order.design_status = "Onay İstendi"
    order.updated_at = datetime.utcnow()
    db.commit()
    write_audit(
        user_id=user.id,
        action="update",
        entity_type="order_design",
        entity_id=order.id,
        detail={"design_status": order.design_status},
    )
    return _to_out(_load_order(db, order.id))


@router.get("/{order_id}/design-files", response_model=list[OrderDesignFileOut])
def list_design_files(
    order_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim")),
) -> list[OrderDesignFileOut]:
    _load_order(db, order_id)
    rows = (
        db.query(OrderDesignFile)
        .filter(OrderDesignFile.order_id == order_id)
        .order_by(OrderDesignFile.id.desc())
        .all()
    )
    return [OrderDesignFileOut.model_validate(r) for r in rows]


@router.post(
    "/{order_id}/design-files",
    response_model=OrderDesignFileOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_design_file(
    order_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış", "üretim")),
) -> OrderDesignFileOut:
    _load_order(db, order_id)
    original = design_store.safe_original_name(file.filename or "dosya")
    stored = design_store.make_stored_name(original)
    dest = design_store.absolute_path(stored)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Boş dosya")
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Dosya 25MB sınırını aşıyor")
    dest.write_bytes(content)
    row = OrderDesignFile(
        order_id=order_id,
        original_filename=original,
        stored_filename=stored,
        content_type=file.content_type,
        size_bytes=len(content),
        uploaded_by_user_id=user.id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    write_audit(
        user_id=user.id,
        action="create",
        entity_type="order_design_file",
        entity_id=row.id,
        detail={"order_id": order_id, "filename": original},
    )
    return OrderDesignFileOut.model_validate(row)


@router.get("/{order_id}/design-files/{file_id}/download")
def download_design_file(
    order_id: int,
    file_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "satış", "üretim")),
):
    row = (
        db.query(OrderDesignFile)
        .filter(OrderDesignFile.id == file_id, OrderDesignFile.order_id == order_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Dosya bulunamadı")
    path = design_store.absolute_path(row.stored_filename)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Dosya diskte yok")
    return FileResponse(
        path,
        media_type=row.content_type or "application/octet-stream",
        filename=row.original_filename,
    )


@router.delete("/{order_id}/design-files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_design_file(
    order_id: int,
    file_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin", "satış")),
) -> None:
    row = (
        db.query(OrderDesignFile)
        .filter(OrderDesignFile.id == file_id, OrderDesignFile.order_id == order_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Dosya bulunamadı")
    path = design_store.absolute_path(row.stored_filename)
    name = row.original_filename
    db.delete(row)
    db.commit()
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
    write_audit(
        user_id=user.id,
        action="delete",
        entity_type="order_design_file",
        entity_id=file_id,
        detail={"order_id": order_id, "filename": name},
    )
