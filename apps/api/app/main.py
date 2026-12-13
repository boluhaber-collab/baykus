from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routers import (
    assets,
    costs,
    directory,
    documents,
    audit,
    auth,
    backups,
    crm,
    customers,
    dashboard,
    dtf,
    expenses,
    finance,
    integrations,
    loans,
    orders,
    price_lists,
    products,
    warehouses,
    purchases,
    quotes,
    reports,
    search,
    settings as settings_router,
    suppliers,
    whatsapp,
    mail,
    sublimation,
    tasks,
)
from app.core.config import get_settings
from app.core.lock_middleware import LockModeMiddleware

cfg = get_settings()

app = FastAPI(title=cfg.app_name, version="0.1.0")

@app.on_event("startup")
def _ensure_lookup_indexes() -> None:
    """SQLite/Postgres: add hot lookup indexes if missing. Never block boot."""
    # Varyant gizleme: product_variants.is_hidden (must run before any variant query)
    try:
        from app.services.variant_schema_migrate import run_startup_migrate as _variant_schema_migrate

        _variant_schema_migrate()
    except Exception as _exc:
        print(f"[baykus] startup variant migrate error: {_exc}", flush=True)
    try:
        from app.db.indexes import ensure_hot_indexes

        ensure_hot_indexes()
    except Exception:
        pass
    # Satış KDV satır bazlı + fatura altı genel indirim sütunları (sipariş sorgularından önce)
    try:
        from app.services.order_tax_migrate import run_startup_migrate as _ot_migrate

        _otr = _ot_migrate()
        if _otr.get("added") or not _otr.get("ok"):
            print(f"[baykus] startup order tax migrate: {_otr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup order tax migrate error: {_exc}", flush=True)
    # Alış KDV satır bazlı + fatura altı genel indirim sütunları
    try:
        from app.services.purchase_tax_migrate import run_startup_migrate as _pt_migrate

        _ptr = _pt_migrate()
        if _ptr.get("added") or not _ptr.get("ok"):
            print(f"[baykus] startup purchase tax migrate: {_ptr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup purchase tax migrate error: {_exc}", flush=True)

    # Teklif: elle müşteri + satır KDV sütunları
    try:
        from app.services.quote_manual_migrate import run_startup_migrate as _q_migrate

        _qr = _q_migrate()
        if _qr.get("added") or not _qr.get("ok"):
            print(f"[baykus] startup quote migrate: {_qr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup quote migrate error: {_exc}", flush=True)

    # Direkt satış Sipariş Alındı → Teslim Edildi (satış faturası); status-only, no ledger re-post
    try:
        from app.services.direct_sale_invoice_migrate import run_startup_migrate

        run_startup_migrate()
    except Exception:
        pass
    # Masraf iptal: expenses.is_cancelled (SQLite ALTER for existing DBs)
    try:
        from app.services.expense_schema_migrate import run_startup_migrate as _expense_schema_migrate

        _res = _expense_schema_migrate()
        if _res is not None:
            print(f"[baykus] startup expense migrate: {_res}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup expense migrate error: {_exc}", flush=True)

    # HTML entity mojibake repair (&#246; → ö) for leftover BH notes
    try:
        from app.services.html_entity_repair_migrate import run_startup_repair

        _rep = run_startup_repair()
        if _rep.get("fixed"):
            print(f"[baykus] startup entity repair: {_rep}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup entity repair error: {_exc}", flush=True)

    # Satış/alış satır açıklaması (line_note)
    try:
        from app.services.line_note_migrate import run_startup_migrate as _ln_migrate

        _lnr = _ln_migrate()
        if _lnr.get("added") or not _lnr.get("ok"):
            print(f"[baykus] startup line_note migrate: {_lnr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup line_note migrate error: {_exc}", flush=True)

    # Varyant kataloğu: variant_options.sort_order + boşsa ürünlerdeki renk/beden/baskı ile doldur
    try:
        from app.services.variant_options import run_startup_migrate as _vo_migrate

        _vor = _vo_migrate()
        if not _vor.get("ok") or _vor.get("added_col") or _vor.get("seeded"):
            print(f"[baykus] startup variant options migrate: {_vor}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup variant options migrate error: {_exc}", flush=True)
    # Fiyat listesi kalem sırası (sort_order)
    try:
        from app.services.price_list_sort_migrate import run_startup_migrate as _pl_sort_migrate

        _pls = _pl_sort_migrate()
        if _pls and (_pls.get("added") or _pls.get("updated")):
            print(f"[baykus] startup price_list sort_order migrate: {_pls}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup price_list sort_order migrate error: {_exc}", flush=True)

    # Kredi taksiti / masraf → kasa/banka bayat bağ onarımı (+ AKBANK kapora geri yükleme)
    try:
        from app.services.movement_link_repair import run_startup_repair as _ml_repair

        _mlr = _ml_repair()
        if _mlr.get("unlinked") or _mlr.get("restored") or not _mlr.get("ok"):
            print(f"[baykus] startup movement link repair: {_mlr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup movement link repair error: {_exc}", flush=True)

    # Çift stok hareketi onarımı (sistem çift kaydı) + çift satış/tahsilat raporu (finans silinmez)
    try:
        from app.services.dupfix_repair import run_startup_repair as _dup_repair

        _dpr = _dup_repair()
        if _dpr.get("stock_duplicates") or not _dpr.get("ok") or any(
            _dpr.get(k) for k in ("duplicate_orders", "double_tahsilat", "duplicate_payments")
        ):
            print(f"[baykus] startup dupfix repair: {_dpr}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup dupfix repair error: {_exc}", flush=True)

    # Depo bakiyesi onarımı: depo toplamı = ürün/varyant toplam stoğu (yalnızca bir kez; yedek + log)
    try:
        from app.services.depofix_repair import run_startup_repair as _depofix

        _dfr = _depofix()
        if _dfr.get("fixed_items") or not _dfr.get("ok"):
            print(f"[baykus] startup depofix repair: { {k: v for k, v in _dfr.items() if k != 'sample'} }", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup depofix repair error: {_exc}", flush=True)

    # Virman: transfer bacakları tahsilat/ödeme olarak etiketlenmişse düzelt
    try:
        from app.services.transfer_labels import run_startup_migrate as _tr_migrate

        _trm = _tr_migrate()
        print(f"[baykus] startup transfer label migrate: {_trm}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup transfer label migrate error: {_exc}", flush=True)

    # E-posta: mail_messages tablosu
    try:
        from app.services.mail_schema_migrate import run_startup_migrate as _mail_schema_migrate

        _mail = _mail_schema_migrate()
        if _mail and (
            not _mail.get("had_mail")
            or _mail.get("account_col_added")
            or _mail.get("assigned_to_account_1")
        ):
            print(f"[baykus] startup mail migrate: {_mail}", flush=True)
    except Exception as _exc:
        print(f"[baykus] startup mail migrate error: {_exc}", flush=True)

    # E-posta: IMAP otomatik senkron (30 dk)
    try:
        from app.services.mail_sync import start_mail_autosync

        start_mail_autosync()
    except Exception as _exc:
        print(f"[baykus] mail autosync start error: {_exc}", flush=True)


# Lock mode gate runs inside CORS (added last = outermost in Starlette)
app.add_middleware(LockModeMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cfg.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for router in (
    auth.router,
    dashboard.router,
    customers.router,
    products.router,
    warehouses.router,
    directory.router,
    documents.router,
    costs.router,
    quotes.router,
    orders.router,
    suppliers.router,
    purchases.router,
    expenses.router,
    finance.router,
    loans.router,
    assets.router,
    dtf.router,
    crm.router,
    price_lists.router,
    reports.router,
    search.router,
    settings_router.router,
    whatsapp.router,
    mail.router,
    audit.router,
    backups.router,
    integrations.router,
    sublimation.router,
    tasks.router,
):
    app.include_router(router, prefix="/api")

@app.get("/health")
def health() -> dict:
    """Sistem / Veri Sağlık Merkezi — public probe (no secrets)."""
    from sqlalchemy import inspect, text
    from app.db.session import SessionLocal, engine
    from app.core.config import get_settings

    settings = get_settings()
    db_url = settings.database_url or ""
    engine_name = "sqlite" if db_url.lower().startswith("sqlite") else "postgres"
    tables: list[dict] = []
    table_count = 0
    db_ok = False
    db_error = None
    counts: dict[str, int] = {}
    orphans: list[dict] = []
    issues: list[dict] = []

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            db_ok = True
        insp = inspect(engine)
        names = sorted(insp.get_table_names())
        table_count = len(names)
        for name in names[:60]:
            if not name.replace("_", "").isalnum():
                continue
            try:
                with engine.connect() as conn:
                    n = conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar()
                tables.append({"table": name, "rows": int(n or 0)})
            except Exception:
                tables.append({"table": name, "rows": None})
    except Exception as exc:  # noqa: BLE001
        db_error = str(exc)[:200]

    # Entity counts + orphan checks (read-only)
    if db_ok:
        try:
            from app.models.customer import Customer, CariMovement
            from app.models.order import Order, OrderLine, Payment
            from app.models.product import Product, StockMovement
            from app.models.supplier import Supplier, Purchase, PurchaseLine
            from app.models.quote import Quote
            from app.models.expense import Expense, ExpenseCategory
            from app.models.finance import CashRegister, BankAccount, CashMovement, BankMovement
            from app.models.task import Task

            db = SessionLocal()
            try:
                def cnt(model):
                    try:
                        return int(db.query(model).count())
                    except Exception:
                        return 0

                counts = {
                    "customers": cnt(Customer),
                    "orders": cnt(Order),
                    "products": cnt(Product),
                    "suppliers": cnt(Supplier),
                    "quotes": cnt(Quote),
                    "expenses": cnt(Expense),
                    "expense_categories": cnt(ExpenseCategory),
                    "cash_registers": cnt(CashRegister),
                    "bank_accounts": cnt(BankAccount),
                    "tasks": cnt(Task),
                    "cari_movements": cnt(CariMovement),
                    "stock_movements": cnt(StockMovement),
                }

                # Orphan: order lines without product (product deleted)
                try:
                    n = (
                        db.query(OrderLine)
                        .filter(OrderLine.product_id.isnot(None))
                        .outerjoin(Product, Product.id == OrderLine.product_id)
                        .filter(Product.id.is_(None))
                        .count()
                    )
                    if n:
                        orphans.append(
                            {
                                "Kategori": "Sipariş",
                                "Önem": "Orta",
                                "Kayıt": f"{n} satır",
                                "Detay": "Sipariş satırında ürün kaydı bulunamadı (orphaned product_id).",
                                "Hedef": "Sipariş Listesi",
                            }
                        )
                except Exception:
                    pass

                try:
                    n = (
                        db.query(Payment)
                        .outerjoin(Order, Order.id == Payment.order_id)
                        .filter(Order.id.is_(None))
                        .count()
                    )
                    if n:
                        orphans.append(
                            {
                                "Kategori": "Sipariş",
                                "Önem": "Yüksek",
                                "Kayıt": f"{n} ödeme",
                                "Detay": "Ödeme kaydı siparişe bağlı değil.",
                                "Hedef": "Sipariş Listesi",
                            }
                        )
                except Exception:
                    pass

                try:
                    n = (
                        db.query(CariMovement)
                        .outerjoin(Customer, Customer.id == CariMovement.customer_id)
                        .filter(Customer.id.is_(None))
                        .count()
                    )
                    if n:
                        orphans.append(
                            {
                                "Kategori": "Müşteri",
                                "Önem": "Yüksek",
                                "Kayıt": f"{n} cari hareket",
                                "Detay": "Cari hareket müşteriye bağlı değil.",
                                "Hedef": "Müşteri Merkezi",
                            }
                        )
                except Exception:
                    pass

                try:
                    n = (
                        db.query(PurchaseLine)
                        .filter(PurchaseLine.product_id.isnot(None))
                        .outerjoin(Product, Product.id == PurchaseLine.product_id)
                        .filter(Product.id.is_(None))
                        .count()
                    )
                    if n:
                        orphans.append(
                            {
                                "Kategori": "Tedarik",
                                "Önem": "Orta",
                                "Kayıt": f"{n} alış satırı",
                                "Detay": "Alış satırında ürün kaydı yok.",
                                "Hedef": "Tedarikçi Kartları",
                            }
                        )
                except Exception:
                    pass

                # Data health checklist items
                try:
                    no_phone = (
                        db.query(Customer)
                        .filter(
                            Customer.is_active.is_(True),
                            (Customer.phone.is_(None)) | (Customer.phone == ""),
                        )
                        .count()
                    )
                    if no_phone:
                        issues.append(
                            {
                                "Kategori": "Müşteri",
                                "Önem": "Orta",
                                "Kayıt": f"{no_phone} müşteri",
                                "Detay": "Telefon numarası eksik.",
                                "Hedef": "Müşteri Merkezi",
                            }
                        )
                except Exception:
                    pass

                try:
                    crit = (
                        db.query(Product)
                        .filter(
                            Product.is_active.is_(True),
                            Product.stock_qty < Product.critical_stock_threshold,
                        )
                        .count()
                    )
                    if crit:
                        issues.append(
                            {
                                "Kategori": "Stok",
                                "Önem": "Orta",
                                "Kayıt": f"{crit} ürün",
                                "Detay": "Kritik stok eşiğinin altında.",
                                "Hedef": "Kritik Stok",
                            }
                        )
                except Exception:
                    pass

                try:
                    if counts.get("cash_registers", 0) == 0:
                        issues.append(
                            {
                                "Kategori": "Finans",
                                "Önem": "Yüksek",
                                "Kayıt": "Kasa",
                                "Detay": "Aktif kasa tanımı yok.",
                                "Hedef": "Hesaplarım",
                            }
                        )
                except Exception:
                    pass

                # expenses.is_cancelled column present?
                try:
                    from sqlalchemy import inspect as sa_inspect

                    insp = sa_inspect(engine)
                    if "expenses" in insp.get_table_names():
                        ecols = {c["name"] for c in insp.get_columns("expenses")}
                        if "is_cancelled" not in ecols:
                            issues.append(
                                {
                                    "Kategori": "Masraf",
                                    "Önem": "Yüksek",
                                    "Kayıt": "expenses.is_cancelled",
                                    "Detay": "Kolon yok — API’yi yeniden başlatın (otomatik migrate).",
                                    "Hedef": "Masraflar",
                                }
                            )
                except Exception:
                    pass

                # Legacy Kapora notes on fully paid sales (display rewrite covers UI; DB optional)
                try:
                    from app.models.finance import CashMovement, BankMovement

                    n_kapora = (
                        db.query(CashMovement)
                        .filter(CashMovement.note.ilike("Kapora %"))
                        .count()
                        + db.query(BankMovement)
                        .filter(BankMovement.note.ilike("Kapora %"))
                        .count()
                    )
                    if n_kapora:
                        issues.append(
                            {
                                "Kategori": "Finans",
                                "Önem": "Düşük",
                                "Kayıt": f"{n_kapora} Kapora notu",
                                "Detay": "Peşin satışlarda listede Tahsilat görünür; DB notu eski kalabilir.",
                                "Hedef": "Hesaplarım",
                            }
                        )
                except Exception:
                    pass

            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001
            issues.append(
                {
                    "Kategori": "Sistem",
                    "Önem": "Yüksek",
                    "Kayıt": "Sağlık taraması",
                    "Detay": str(exc)[:180],
                    "Hedef": "SQLite Kontrol",
                }
            )

    checks = [
        {"name": "API", "status": "Tamam", "detail": "Uvicorn yanıt veriyor"},
        {
            "name": "Veritabanı",
            "status": "Tamam" if db_ok else "Hata",
            "detail": engine_name if db_ok else (db_error or "bağlantı yok"),
        },
        {
            "name": "Tablo sayısı",
            "status": "Tamam" if table_count else "Uyarı",
            "detail": str(table_count),
        },
        {
            "name": "Kayıt özeti",
            "status": "Tamam" if counts else "Uyarı",
            "detail": ", ".join(f"{k}={v}" for k, v in list(counts.items())[:6]) or "—",
        },
        {
            "name": "Yetim kayıt",
            "status": "Tamam" if not orphans else "Uyarı",
            "detail": f"{len(orphans)} sorun" if orphans else "Yok",
        },
        {
            "name": "Veri sağlık",
            "status": "Tamam" if not issues else "Uyarı",
            "detail": f"{len(issues)} uyarı" if issues else "Temiz",
        },
    ]

    return {
        "status": "ok" if db_ok else "degraded",
        "service": "baykus-api",
        "database": {
            "ok": db_ok,
            "engine": engine_name,
            "table_count": table_count,
            "error": db_error,
        },
        "sqlite_tables": tables if engine_name == "sqlite" else tables,
        "counts": counts,
        "orphans": orphans,
        "data_issues": issues,
        "checks": checks,
    }
