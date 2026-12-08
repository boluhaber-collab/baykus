"use client";

import { useRef } from "react";

/**
 * Belge düzeyi "Bedelsiz (0 TL)" seçeneği.
 * İşaretlenince satır fiyatları / indirimler 0'a çekilir (önceki değerler saklanır,
 * kaldırılınca geri gelir); ödeme/tahsilat satırları temizlenir ve gizlenir.
 * Stok hareketi normal işler (satışta düşer, alışta artar); kasa/banka/cari para hareketi olmaz.
 */
export function useBedelsizPrices<T extends { key: string }>(
  lines: T[],
  setLines: (updater: (prev: T[]) => T[]) => void,
  priceFields: (keyof T)[],
) {
  const saved = useRef<Map<string, Partial<T>> | null>(null);

  function zeroPatch(): Partial<T> {
    const p: Partial<T> = {};
    for (const f of priceFields) (p as Record<string, unknown>)[f as string] = "0";
    return p;
  }

  function apply(on: boolean) {
    if (on) {
      const m = new Map<string, Partial<T>>();
      for (const l of lines) {
        const snap: Partial<T> = {};
        for (const f of priceFields) snap[f] = l[f];
        m.set(l.key, snap);
      }
      saved.current = m;
      setLines((prev) => prev.map((l) => ({ ...l, ...zeroPatch() })));
    } else {
      const m = saved.current;
      saved.current = null;
      if (m) {
        setLines((prev) => prev.map((l) => (m.has(l.key) ? { ...l, ...m.get(l.key)! } : l)));
      }
    }
  }

  return { apply };
}

type Props = {
  checked: boolean;
  onChange: (v: boolean) => void;
  kind: "satis" | "alis";
  disabled?: boolean;
};

export default function BedelsizToggle({ checked, onChange, kind, disabled }: Props) {
  const label = kind === "satis" ? "Bedelsiz satış (0 TL)" : "Bedelsiz alış (0 TL)";
  const hint =
    kind === "satis"
      ? "Ürünler stoktan düşer; kasa/banka tahsilatı ve cari borç oluşmaz."
      : "Ürünler stoğa girer; kasa/banka ödemesi ve tedarikçi cari borcu oluşmaz.";
  return (
    <label
      className={`flex items-start gap-2 rounded border px-2.5 py-1.5 text-xs font-medium ${
        checked ? "border-violet-300 bg-violet-50 text-violet-900" : "border-baykus-line bg-white"
      } ${disabled ? "opacity-60" : "cursor-pointer"}`}
    >
      <input
        type="checkbox"
        className="mt-0.5"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>
        {label}
        <span className="block text-[10px] font-normal text-baykus-muted">{hint}</span>
      </span>
    </label>
  );
}

export function BedelsizBadge({ className = "" }: { className?: string }) {
  return (
    <span
      className={`inline-block rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-bold text-violet-800 align-middle ${className}`}
      title="Bedelsiz (0 TL) — stok işlendi, para hareketi yok"
    >
      Bedelsiz
    </span>
  );
}
