"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { apiFetch, AppSettings, Customer, Product, ProductPricingInfo, QUOTE_STATUSES, formatMoney } from "@/lib/api";
import LiveSearchSelect, { useCustomerSearch, useProductSearch } from "@/components/LiveSearchSelect";
import ManualCustomerFields, { EMPTY_MANUAL, ManualCustomer } from "@/components/ManualCustomerFields";
import { computeInvoice, formatRate, parseNum } from "@/lib/invoiceTotals";

type Line = {
  key: string;
  product_id: string;
  description: string;
  quantity: string;
  size: string;
  color: string;
  print_type: string;
  unit_price: string;
  tax_rate: string;
  stock_qty?: number | null;
  is_critical?: boolean;
};

function emptyLine(): Line {
  return {
    key: Math.random().toString(36).slice(2),
    product_id: "",
    description: "",
    quantity: "1",
    size: "",
    color: "",
    print_type: "",
    unit_price: "0",
    tax_rate: "0",
    stock_qty: null,
    is_critical: false,
  };
}

export default function NewQuotePage() {
  const router = useRouter();
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const customerSearch = useCustomerSearch(customers, setCustomers);
  const productSearch = useProductSearch(products, setProducts);
  const [customerId, setCustomerId] = useState("");
  const [manualMode, setManualMode] = useState(false);
  const [manual, setManual] = useState<ManualCustomer>({ ...EMPTY_MANUAL });
  const [status, setStatus] = useState("Taslak");
  const [notes, setNotes] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [discount, setDiscount] = useState("0");
  const [lines, setLines] = useState<Line[]>([emptyLine()]);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const selectedCustomer = useMemo(
    () => customers.find((c) => String(c.id) === customerId) || null,
    [customers, customerId],
  );

  useEffect(() => {
    Promise.all([
      apiFetch<Customer[]>("/api/customers?limit=1000"),
      apiFetch<Product[]>("/api/products?active_only=true&limit=1000"),
      apiFetch<AppSettings>("/api/settings/app").catch(() => null),
    ])
      .then(([c, p, s]) => {
        setCustomers(c);
        setProducts(p);
        if (s) setSettings(s);
      })
      .catch((e) => setError(e.message));
  }, []);

  const calc = useMemo(
    () =>
      computeInvoice(
        lines.map((l) => ({
          qty: Math.max(1, parseNum(l.quantity) || 1),
          price: parseNum(l.unit_price),
          discount: 0,
          rate: parseNum(l.tax_rate),
        })),
        "amount",
        parseNum(discount),
      ),
    [lines, discount],
  );

  function updateLine(key: string, patch: Partial<Line>) {
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    const payloadLines = lines
      .filter((l) => l.description.trim())
      .map((l) => ({
        product_id: l.product_id ? Number(l.product_id) : null,
        description: l.description.trim(),
        quantity: Math.max(1, Number(l.quantity) || 1),
        size: l.size || null,
        color: l.color || null,
        print_type: l.print_type || null,
        unit_price: Number(l.unit_price) || 0,
        tax_rate: Number(l.tax_rate) || 0,
        discount_rate: 0,
        discount_amount: 0,
      }));
    if (!payloadLines.length) {
      setError("En az bir satır gerekli");
      return;
    }
    if (manualMode && !manual.name.trim() && !manual.phone.trim()) {
      setError("Manuel müşteri için en az Ad/Firma veya Telefon girin");
      return;
    }
    setBusy(true);
    try {
      const created = await apiFetch<{ id: number }>("/api/quotes", {
        method: "POST",
        body: JSON.stringify({
          customer_id: !manualMode && customerId ? Number(customerId) : null,
          manual_name: manualMode ? manual.name.trim() || null : null,
          manual_phone: manualMode ? manual.phone.trim() || null : null,
          manual_email: manualMode ? manual.email.trim() || null : null,
          manual_address: manualMode ? manual.address.trim() || null : null,
          status,
          notes: notes || null,
          valid_until: validUntil || null,
          discount_amount: Number(discount) || 0,
          lines: payloadLines,
        }),
      });
      router.push(`/quotes/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kayıt hatası");
    } finally {
      setBusy(false);
    }
  }

  const input = "w-full rounded-lg border border-baykus-line px-3 py-2 text-sm";

  return (
    <div>
      <Link href="/quotes" className="text-sm text-baykus-primary hover:underline">
        ← Teklifler
      </Link>
      <h1 className="text-2xl font-bold mt-2 mb-6">Yeni Teklif</h1>
      {error && <div className="mb-4 rounded-lg bg-red-50 text-red-700 px-4 py-2 text-sm">{error}</div>}
      <form onSubmit={onSubmit} className="space-y-6">
        <div className="rounded-xl border bg-white p-5 shadow-sm grid md:grid-cols-2 gap-4">
          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="block text-xs text-baykus-muted">{manualMode ? "Manuel müşteri" : "Müşteri Ara"}</label>
              <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-600 cursor-pointer">
                <input
                  type="checkbox"
                  checked={manualMode}
                  onChange={(e) => {
                    setManualMode(e.target.checked);
                    if (e.target.checked) setCustomerId("");
                  }}
                />
                Manuel müşteri (cari yok)
              </label>
            </div>
            {manualMode ? (
              <ManualCustomerFields value={manual} onChange={setManual} inputClassName={input} />
            ) : (
              <LiveSearchSelect
                value={customerId}
                onChange={(id) => setCustomerId(id)}
                options={customerSearch.options}
                fetchMatches={customerSearch.fetchMatches}
                placeholder="Ad / telefon / firma…"
                inputClassName={input}
              />
            )}
            {!manualMode && selectedCustomer && (
              <div className="mt-2 rounded-lg border border-baykus-line bg-baykus-bg px-3 py-2 text-xs space-y-1">
                <div>
                  Telefon: <strong>{selectedCustomer.phone || "—"}</strong>
                </div>
                <div className="flex flex-wrap gap-2 items-center">
                  <span>
                    Açık bakiye:{" "}
                    <strong className="tabular-nums">{formatMoney(Number(selectedCustomer.balance || 0))}</strong>
                  </span>
                  <Link href={`/customers/${selectedCustomer.id}`} className="text-baykus-primary hover:underline">
                    Cari kartı →
                  </Link>
                </div>
              </div>
            )}
          </div>
          <div>
            <label className="block text-xs text-baykus-muted mb-1">Durum</label>
            <select className={input} value={status} onChange={(e) => setStatus(e.target.value)}>
              {QUOTE_STATUSES.filter((s) => s !== "Siparişe Dönüştü").map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-baykus-muted mb-1">Geçerlilik</label>
            <input type="date" className={input} value={validUntil} onChange={(e) => setValidUntil(e.target.value)} />
          </div>
          <div>
            <label className="block text-xs text-baykus-muted mb-1">İskonto (₺)</label>
            <input type="number" min={0} step="0.01" className={input} value={discount} onChange={(e) => setDiscount(e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <label className="block text-xs text-baykus-muted mb-1">Notlar</label>
            <textarea className={input} rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </div>
        </div>

        <div className="rounded-xl border bg-white p-5 shadow-sm space-y-3">
          <div className="flex justify-between items-center">
            <h2 className="font-semibold">Satırlar</h2>
            <button type="button" className="rounded-lg border px-3 py-1.5 text-sm" onClick={() => setLines((p) => [...p, emptyLine()])}>
              + Satır
            </button>
          </div>
          {lines.map((line, idx) => (
            <div key={line.key} className="grid md:grid-cols-6 gap-2 rounded-lg bg-baykus-bg p-3 border">
              <div className="md:col-span-2">
                <label className="text-[10px] text-baykus-muted">Ürün ara #{idx + 1}</label>
                <LiveSearchSelect
                  value={line.product_id}
                  inputClassName={input}
                  options={productSearch.options}
                  fetchMatches={productSearch.fetchMatches}
                  placeholder="Ürün ara…"
                  onChange={async (pid) => {
                    const prod = products.find((p) => String(p.id) === pid);
                    updateLine(line.key, {
                      product_id: pid,
                      description: prod?.name || (pid ? line.description : ""),
                      unit_price: prod ? String(prod.base_price ?? 0) : line.unit_price,
                      stock_qty: prod?.stock_qty ?? null,
                      is_critical: Boolean(prod?.is_critical),
                    });
                    if (!pid) return;
                    try {
                      const info = await apiFetch<ProductPricingInfo>(`/api/products/${pid}/pricing`);
                      updateLine(line.key, {
                        description: info.name || prod?.name || line.description,
                        unit_price: String(info.unit_price ?? 0),
                        stock_qty: info.stock_qty,
                        is_critical: info.is_critical,
                      });
                    } catch {
                      /* keep fallback */
                    }
                  }}
                />
                {line.product_id && (
                  <div className="mt-1 text-[11px] text-baykus-muted">
                    Stok:{" "}
                    <strong
                      className={
                        line.is_critical ||
                        (line.stock_qty != null && Number(line.quantity) > line.stock_qty)
                          ? "text-red-700"
                          : ""
                      }
                    >
                      {line.stock_qty ?? "—"}
                    </strong>
                    {line.stock_qty != null && Number(line.quantity) > line.stock_qty && (
                      <span className="ml-2 text-red-700 font-medium">Miktar stoktan fazla!</span>
                    )}
                  </div>
                )}
              </div>
              <div className="md:col-span-2">
                <label className="text-[10px] text-baykus-muted">Açıklama</label>
                <input className={input} value={line.description} onChange={(e) => updateLine(line.key, { description: e.target.value })} required />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">Adet</label>
                <input className={input} type="number" min={1} value={line.quantity} onChange={(e) => updateLine(line.key, { quantity: e.target.value })} />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">Birim ₺</label>
                <input className={input} type="number" min={0} step="0.01" value={line.unit_price} onChange={(e) => updateLine(line.key, { unit_price: e.target.value })} />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">KDV %</label>
                <input className={input} type="number" min={0} max={100} step="0.01" value={line.tax_rate} onChange={(e) => updateLine(line.key, { tax_rate: e.target.value })} />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">Beden</label>
                <input className={input} value={line.size} onChange={(e) => updateLine(line.key, { size: e.target.value })} />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">Renk</label>
                <input className={input} value={line.color} onChange={(e) => updateLine(line.key, { color: e.target.value })} />
              </div>
              <div>
                <label className="text-[10px] text-baykus-muted">Baskı</label>
                <input className={input} value={line.print_type} onChange={(e) => updateLine(line.key, { print_type: e.target.value })} />
              </div>
            </div>
          ))}
        </div>

        <div className="rounded-xl border bg-white p-5 shadow-sm">
          <h2 className="font-semibold mb-2">Genel Toplam</h2>
          <div className="ml-auto max-w-sm space-y-1 text-sm tabular-nums">
            <div className="flex justify-between"><span className="text-baykus-muted">Ara Toplam (KDV Hariç)</span><span>{formatMoney(calc.subtotal)}</span></div>
            <div className="flex justify-between"><span className="text-baykus-muted">Toplam İskonto</span><span>{formatMoney(calc.generalDiscount)}</span></div>
            {calc.taxByRate.map((t) => (
              <div key={t.rate} className="flex justify-between"><span className="text-baykus-muted">KDV %{formatRate(t.rate)}</span><span>{formatMoney(t.amount)}</span></div>
            ))}
            <div className="flex justify-between border-t pt-1 font-bold text-base"><span>Genel Toplam (KDV Dahil)</span><span>{formatMoney(calc.total)}</span></div>
          </div>
        </div>

        {(settings?.teklif_sablon_sartlar_goster === "Evet" || settings?.teklif_sablon_kapanis) && (
          <div className="rounded-xl border bg-white p-5 shadow-sm space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-semibold">Teklif Şartları / Şablon</h2>
              <Link href="/settings?tab=sablon" className="text-xs text-baykus-primary hover:underline">
                Şablon Yönetimi →
              </Link>
            </div>
            {settings.teklif_sablon_baslik && (
              <div>
                <div className="text-[10px] text-baykus-muted uppercase">Başlık</div>
                <div className="text-sm font-bold">{settings.teklif_sablon_baslik}</div>
                {settings.teklif_sablon_alt_baslik && (
                  <div className="text-xs text-baykus-muted">{settings.teklif_sablon_alt_baslik}</div>
                )}
              </div>
            )}
            {settings.teklif_sablon_sartlar_goster === "Evet" && settings.teklif_sablon_sartlar && (
              <div>
                <div className="text-[10px] text-baykus-muted uppercase mb-1">Şartlar</div>
                <pre className="whitespace-pre-wrap text-xs bg-baykus-bg rounded-lg border px-3 py-2 font-sans">
{settings.teklif_sablon_sartlar}
                </pre>
              </div>
            )}
            {settings.teklif_sablon_kapanis && (
              <div>
                <div className="text-[10px] text-baykus-muted uppercase mb-1">Kapanış</div>
                <p className="text-xs text-slate-700">{settings.teklif_sablon_kapanis}</p>
              </div>
            )}
            <p className="text-[11px] text-baykus-muted">
              PDF çıktısında Şablon Yönetimi alanları kullanılır (Ayarlar › Şablon Yönetimi).
            </p>
          </div>
        )}

        <div className="flex gap-2">
          <button disabled={busy} type="submit" className="rounded-lg bg-baykus-primary text-white px-5 py-2 text-sm font-medium disabled:opacity-50">
            {busy ? "Kaydediliyor…" : "Teklifi Kaydet"}
          </button>
          <Link href="/quotes" className="rounded-lg border px-5 py-2 text-sm">
            Vazgeç
          </Link>
        </div>
      </form>
    </div>
  );
}
