"""Depo bakiyesi (warehouse_stocks) onarımı.

Sorun: Satışlar (64c4776'dan önce) ve alışlar depo bakiyesine yazmadığı için, ürün/varyant TOPLAM
stoğu ile depo bazlı bakiyelerin toplamı birbirinden ayrışmıştı (transferde toplam stok bozulabilir).

Çözüm (güvenli):
  * Toplam stok adetlerine (products.stock_qty / product_variants.stock_qty) HİÇ dokunulmaz.
  * Her ürün/varyant için depo toplamı = mevcut toplam stok olacak şekilde bakiyeler yeniden kurulur:
      - Depo bilgisi taşıyan stok hareketlerinden (artış +, azalış −) depo bazlı net miktar hesaplanır.
      - Geçmişten depo anlaşılamayan kalan (açılış stoğu vb.) Ana Depo'ya yazılır; böylece depo toplamı
        ürün/varyant toplam stoğuna eşit olur.
      - Bir depo negatife düşerse 0'a çekilir, fark Ana Depo'ya kaydırılır (toplam korunur).
  * Depo bakiyelerinin toplamı zaten toplam stoğa eşitse o satıra dokunulmaz (elle yapılmış transfer/sayım korunur).
  * Hizmet ürünleri ve silinmiş varyantlara ait hareketler atlanır.
  * Değişiklik yapılacaksa önce baykus.db.before_depofix_<zaman> yedeği alınır; depofix_repair.log dosyasına
    ürün/varyant/depo bazında önce/sonra yazılır. İdempotenttir (ikinci çalıştırmada değişiklik kalmaz).

Elle kuru çalıştırma:  python -m app.services.depofix_repair --dry-run [db_yolu]
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_WH = "Ana Depo"
SETTING_KEY = "depofix_repair_v1_done"


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def plan_repair(conn: sqlite3.Connection) -> dict[str, Any]:
    """Değişiklik planı: [{product_id, variant_id, total, before:{depo:adet}, after:{depo:adet}}]."""
    canon: dict[str, str] = {}
    for (name,) in conn.execute("SELECT name FROM warehouses"):
        n = (name or "").strip()
        if n:
            canon.setdefault(n.casefold(), n)
    canon.setdefault(DEFAULT_WH.casefold(), DEFAULT_WH)

    def cname(v: Any) -> str | None:
        n = (str(v) if v is not None else "").strip()
        if not n:
            return None
        return canon.setdefault(n.casefold(), n)

    ptype = {r[0]: (r[1] or "stoklu") for r in conn.execute("SELECT id, product_type FROM products")}
    ptotal = {r[0]: int(r[1] or 0) for r in conn.execute("SELECT id, stock_qty FROM products")}
    has_var: set[int] = set()
    targets: dict[tuple[int, int], int] = {}  # (product_id, variant_key) -> toplam stok
    for vid, pid, qty in conn.execute("SELECT id, product_id, stock_qty FROM product_variants"):
        if pid not in ptype or ptype[pid] == "hizmet":
            continue
        has_var.add(pid)
        targets[(pid, vid)] = int(qty or 0)
    for pid, t in ptype.items():
        if t != "hizmet" and pid not in has_var:
            targets[(pid, 0)] = ptotal.get(pid, 0)

    from_mov: dict[tuple[int, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for pid, vid, direction, qty, wh in conn.execute(
        "SELECT product_id, variant_id, direction, quantity, warehouse FROM stock_movements"
    ):
        key = (pid, int(vid or 0))
        if key not in targets:
            continue
        w = cname(wh)
        if w is None:
            continue  # depo bilinmiyor → kalan olarak Ana Depo'ya düşer
        q = int(qty or 0)
        from_mov[key][w] += q if direction == "increase" else -q

    current: dict[tuple[int, int], dict[str, int]] = defaultdict(dict)
    row_ids: dict[tuple[int, int, str], int] = {}
    for rid, pid, vk, wh, qty in conn.execute(
        "SELECT id, product_id, variant_key, warehouse, quantity FROM warehouse_stocks"
    ):
        w = cname(wh) or DEFAULT_WH
        current[(pid, int(vk or 0))][w] = current[(pid, int(vk or 0))].get(w, 0) + int(qty or 0)
        row_ids[(pid, int(vk or 0), w)] = rid

    changes: list[dict[str, Any]] = []
    already_ok = 0
    for key, total in sorted(targets.items()):
        cur = current.get(key, {})
        if cur and sum(cur.values()) == total:
            already_ok += 1
            continue
        if not cur and total == 0 and not from_mov.get(key):
            already_ok += 1
            continue
        raw = dict(from_mov.get(key, {}))
        others = {d: max(0, q) for d, q in raw.items() if d != DEFAULT_WH and q != 0 and max(0, q) > 0}
        clamped = any(q < 0 for d, q in raw.items() if d != DEFAULT_WH)
        if total < 0:
            others = {}
        elif sum(others.values()) > total:
            # Depo toplamı toplam stoğu aşıyor → büyük depodan başlayarak kıs (toplam korunur)
            clamped = True
            excess = sum(others.values()) - total
            for d in sorted(others, key=lambda x: (-others[x], x)):
                cut = min(others[d], excess)
                others[d] -= cut
                excess -= cut
                if not excess:
                    break
            others = {d: q for d, q in others.items() if q > 0}
        after = dict(others)
        after[DEFAULT_WH] = total - sum(others.values())
        after = {d: q for d, q in after.items() if q != 0 or d == DEFAULT_WH}
        # Mevcut ama artık hesaplanmayan depolar 0'a çekilir (satır silinmez)
        for d in cur:
            after.setdefault(d, 0)
        if {d: q for d, q in after.items() if q or d in cur} == cur:
            already_ok += 1
            continue
        changes.append(
            {
                "product_id": key[0],
                "variant_id": key[1] or None,
                "total_stock": total,
                "before": cur,
                "after": after,
                "clamped": clamped,
            }
        )
    return {"changes": changes, "already_ok": already_ok, "checked": len(targets), "row_ids": row_ids}


def apply_repair(conn: sqlite3.Connection, plan: dict[str, Any]) -> int:
    row_ids = plan["row_ids"]
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f")
    n = 0
    for c in plan["changes"]:
        pid, vid = c["product_id"], c["variant_id"]
        vk = int(vid or 0)
        for wh, qty in c["after"].items():
            rid = row_ids.get((pid, vk, wh))
            if rid is None:
                # büyük/küçük harf ya da boşluk farkıyla kayıtlı satırı bul
                for (p2, v2, w2), r2 in row_ids.items():
                    if p2 == pid and v2 == vk and w2.casefold() == wh.casefold():
                        rid = r2
                        break
            if rid is not None:
                conn.execute(
                    "UPDATE warehouse_stocks SET quantity = ?, warehouse = ?, updated_at = ? WHERE id = ?",
                    (int(qty), wh, now, rid),
                )
            else:
                conn.execute(
                    "INSERT INTO warehouse_stocks (product_id, variant_id, variant_key, warehouse, quantity, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (pid, vid, vk, wh, int(qty), now),
                )
            n += 1
    return n


def _db_path() -> Path | None:
    from app.db.session import engine

    if engine.url.get_backend_name() != "sqlite":
        return None
    db = engine.url.database
    if not db or db == ":memory:":
        return None
    return Path(db).resolve()


def _names(conn: sqlite3.Connection) -> tuple[dict[int, str], dict[int, str]]:
    pn = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM products")}
    vn = {}
    for vid, name, color, size in conn.execute(
        "SELECT id, COALESCE(name,''), COALESCE(color,''), COALESCE(size,'') FROM product_variants"
    ):
        vn[vid] = name or " / ".join(x for x in (color, size) if x)
    return pn, vn


def run_repair(
    dry_run: bool = False, db_path: str | Path | None = None, *, force: bool = False, once: bool = False
) -> dict[str, Any]:
    """once=True: ayar anahtarı (app_settings) ile yalnızca bir kez çalışır (açılış). force: anahtarı yok say."""
    try:
        path = Path(db_path).resolve() if db_path else _db_path()
        if not path or not path.exists():
            return {"ok": True, "skipped": "no sqlite db"}
        conn = sqlite3.connect(str(path), timeout=30)
        try:
            need = {"products", "product_variants", "stock_movements", "warehouse_stocks", "warehouses"}
            if not need <= _tables(conn):
                return {"ok": True, "skipped": "tables missing"}
            has_settings = "app_settings" in _tables(conn)
            if once and not force and has_settings:
                if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (SETTING_KEY,)).fetchone():
                    return {"ok": True, "skipped": "already done"}
            plan = plan_repair(conn)
            ch = plan["changes"]
            summary: dict[str, Any] = {
                "ok": True,
                "dry_run": dry_run,
                "checked": plan["checked"],
                "already_consistent": plan["already_ok"],
                "fixed_items": len(ch),
                "clamped_items": sum(1 for c in ch if c["clamped"]),
            }
            pn, vn = _names(conn)
            detail = [
                {
                    "product_id": c["product_id"],
                    "product": pn.get(c["product_id"]),
                    "variant_id": c["variant_id"],
                    "variant": vn.get(c["variant_id"]) if c["variant_id"] else None,
                    "total_stock": c["total_stock"],
                    "before": c["before"],
                    "after": c["after"],
                    "clamped": c["clamped"],
                }
                for c in ch
            ]
            if dry_run:
                summary["sample"] = detail[:15]
                return summary
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            if ch:
                backup = path.with_name(f"{path.name}.before_depofix_{ts}")
                bconn = sqlite3.connect(str(backup))
                with bconn:
                    conn.backup(bconn)
                bconn.close()
                summary["backup"] = backup.name
                tot_before = conn.execute(
                    "SELECT (SELECT COALESCE(SUM(stock_qty),0) FROM products), (SELECT COALESCE(SUM(stock_qty),0) FROM product_variants)"
                ).fetchone()
                with conn:
                    rows = apply_repair(conn, plan)
                tot_after = conn.execute(
                    "SELECT (SELECT COALESCE(SUM(stock_qty),0) FROM products), (SELECT COALESCE(SUM(stock_qty),0) FROM product_variants)"
                ).fetchone()
                summary["rows_written"] = rows
                summary["stock_totals_unchanged"] = tuple(tot_before) == tuple(tot_after)
                try:
                    with open(path.with_name("depofix_repair.log"), "a", encoding="utf-8") as fh:
                        fh.write(
                            json.dumps({"at": ts, **summary, "changes": detail}, ensure_ascii=False, default=str) + "\n"
                        )
                except Exception:  # noqa: BLE001
                    pass
            if once and has_settings:
                with conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO app_settings (id, key, value, updated_at) VALUES "
                        "((SELECT id FROM app_settings WHERE key = ?), ?, ?, ?)",
                        (SETTING_KEY, SETTING_KEY, f"{ts}: fixed={len(ch)}", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f")),
                    )
            return summary
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}


def run_startup_repair() -> dict[str, Any]:
    return run_repair(once=True)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = run_repair(dry_run="--dry-run" in sys.argv, db_path=args[0] if args else None, force=True)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
