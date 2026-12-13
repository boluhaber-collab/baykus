"""Ödeme / tahsilat hareketi için "nasıl ödendi" detayı (kasa / banka hesabı, ödeme şekli)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.finance import BankAccount, BankMovement, CashMovement, CashRegister
from app.utils.bh_note import parse_bh_note

_TYPE_LABELS = {
    "kredi kartı": "Kredi kartı",
    "kredi karti": "Kredi kartı",
    "banka": "Banka havale/EFT",
    "pos": "POS (kredi kartı)",
    "şirket ortağı": "Şirket ortağı hesabı",
    "sirket ortagi": "Şirket ortağı hesabı",
    "çek": "Çek",
    "cek": "Çek",
    "senet": "Senet",
}

_METHOD_WORDS = {
    "nakit": "Nakit",
    "cash": "Nakit",
    "banka": "Banka havale/EFT",
    "havale": "Banka havale/EFT",
    "eft": "Banka havale/EFT",
    "havale/eft": "Banka havale/EFT",
    "transfer": "Banka havale/EFT",
    "kredi kartı": "Kredi kartı",
    "kredi karti": "Kredi kartı",
    "kredi_karti": "Kredi kartı",
    "kart": "Kredi kartı",
    "kk": "Kredi kartı",
    "pos": "POS (kredi kartı)",
    "çek": "Çek",
    "cek": "Çek",
    "senet": "Senet",
    "mahsup": "Cari mahsup",
}


def _f(v: Any) -> float:
    try:
        return float(Decimal(str(v or 0)))
    except Exception:  # noqa: BLE001
        return 0.0


def method_from_word(word: str | None) -> str | None:
    w = (word or "").strip().casefold()
    if not w:
        return None
    return _METHOD_WORDS.get(w) or (word or "").strip()


def build_payment_detail(
    db: Session,
    *,
    party: str,
    movement: Any,
) -> dict[str, Any]:
    """party: 'supplier' | 'customer'. movement: SupplierMovement | CariMovement."""
    if party == "supplier":
        cash_q = db.query(CashMovement).filter(CashMovement.supplier_movement_id == movement.id)
        bank_q = db.query(BankMovement).filter(BankMovement.supplier_movement_id == movement.id)
        doc_id = movement.purchase_id
        doc_no = movement.purchase.purchase_number if getattr(movement, "purchase", None) is not None else None
    else:
        cash_q = db.query(CashMovement).filter(CashMovement.cari_movement_id == movement.id)
        bank_q = db.query(BankMovement).filter(BankMovement.cari_movement_id == movement.id)
        doc_id = movement.order_id
        doc_no = movement.order.order_number if getattr(movement, "order", None) is not None else None

    accounts: list[dict[str, Any]] = []
    for cm in cash_q.order_by(CashMovement.id).all():
        reg = db.get(CashRegister, cm.cash_register_id)
        accounts.append(
            {
                "kind": "kasa",
                "name": (reg.name if reg else "Kasa"),
                "institution": None,
                "account_type": "Kasa",
                "method": "Nakit",
                "amount": _f(cm.amount),
            }
        )
    for bm in bank_q.order_by(BankMovement.id).all():
        acc = db.get(BankAccount, bm.bank_account_id)
        atype = (acc.account_type if acc else None) or "Banka"
        accounts.append(
            {
                "kind": "banka",
                "name": (acc.name if acc else "Banka hesabı"),
                "institution": (acc.institution if acc else None),
                "account_type": atype,
                "method": _TYPE_LABELS.get(atype.strip().casefold(), atype),
                "amount": _f(bm.amount),
            }
        )

    parsed = parse_bh_note(movement.note)
    credit, debit = _f(movement.credit), _f(movement.debit)
    amount = credit if credit > 0 else debit
    mtype = movement.movement_type

    methods: list[str] = []
    for a in accounts:
        if a["method"] not in methods:
            methods.append(a["method"])
    method = " + ".join(methods) if methods else None
    source = "kasa/banka"
    if not method and parsed.get("odeme"):
        method = method_from_word(parsed.get("odeme"))
        source = "BizimHesap kaydı"
    if not method and mtype == "adjustment":
        method = "Cari mahsup / düzeltme"
        source = "cari"
    if not method and doc_id:
        # Satış/alış ekranından alınan ödeme: sipariş ödeme satırındaki yöntem
        try:
            from app.models.order import Payment

            if party == "customer":
                pay = (
                    db.query(Payment)
                    .filter(Payment.order_id == doc_id)
                    .order_by(Payment.id)
                    .all()
                )
                pay = [p for p in pay if abs(_f(p.amount) - amount) < 0.005] or pay
                ms = []
                for p in pay:
                    m = method_from_word(p.method)
                    if m and m not in ms:
                        ms.append(m)
                if ms:
                    method = " + ".join(ms)
                    source = "satış ödemesi"
        except Exception:  # noqa: BLE001
            pass
    if not method:
        method = "Belirtilmemiş (kasa/banka hareketi bağlı değil)"
        source = "yok"

    desc = parsed.get("aciklama") if parsed.get("is_bh") else (parsed.get("display_note") or "")
    return {
        "movement_id": movement.id,
        "movement_type": mtype,
        "date": movement.movement_date.isoformat() if movement.movement_date else None,
        "amount": amount,
        "method": method,
        "method_source": source,
        "accounts": accounts,
        "description": desc or None,
        "document_id": doc_id,
        "document_no": doc_no,
        "bh_import": bool(parsed.get("is_bh")),
        "bh_belge": parsed.get("belge"),
        "bh_user": parsed.get("kullanici"),
    }
