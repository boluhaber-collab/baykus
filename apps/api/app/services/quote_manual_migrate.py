"""Teklif: elle müşteri alanları + satır KDV oranı + KDV toplamı sütunları (yalnızca eksikleri ekler)."""

from __future__ import annotations

from typing import Any

_QUOTE_COLS = {
    "manual_name": "VARCHAR(255)",
    "manual_phone": "VARCHAR(50)",
    "manual_email": "VARCHAR(255)",
    "manual_address": "TEXT",
    "subtotal": "NUMERIC(12, 2) NOT NULL DEFAULT 0",
    "tax_amount": "NUMERIC(12, 2) NOT NULL DEFAULT 0",
}
_LINE_COLS = {
    "tax_rate": "NUMERIC(5, 2) NOT NULL DEFAULT 0",
}


def run_startup_migrate() -> dict[str, Any]:
    try:
        from sqlalchemy import inspect, text

        from app.db.session import engine

        insp = inspect(engine)
        tables = set(insp.get_table_names())
        added: list[str] = []
        with engine.begin() as conn:
            for table, cols in (("quotes", _QUOTE_COLS), ("quote_lines", _LINE_COLS)):
                if table not in tables:
                    continue
                have = {c["name"] for c in insp.get_columns(table)}
                for name, ddl in cols.items():
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                        added.append(f"{table}.{name}")
            if "quotes.subtotal" in added and "quote_lines" in tables:
                # Mevcut tekliflerde ara toplam = Σ satır tutarı (toplamlar değişmez, KDV 0)
                conn.execute(
                    text(
                        "UPDATE quotes SET subtotal = COALESCE((SELECT SUM(line_total) FROM quote_lines l "
                        "WHERE l.quote_id = quotes.id), 0)"
                    )
                )
        return {"ok": True, "added": added}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
