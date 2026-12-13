"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  AppSettings,
  Customer,
  Product,
  QuoteDetail,
  QUOTE_STATUSES,
  apiFetch,
  formatMoney,
  quoteStatusBadgeClass,
} from "@/lib/api";
import LiveSearchSelect, { useCustomerSearch, useProductSearch } from "@/components/LiveSearchSelect";
import ManualCustomerFields, { EMPTY_MANUAL, ManualCustomer } from "@/components/ManualCustomerFields";
import QuotePdfActions from "@/components/QuotePdfActions";
import ConvertQuoteModal, { ConvertMode } from "@/components/ConvertQuoteModal";
import { computeInvoice, formatRate, parseNum } from "@/lib/invoiceTotals";
import { formatTrDate } from "@/lib/dates";

type EditLine = {
  key: string;
  product_id: string;
  description: string;
  quantity: string;
  size: string;
  color: string;
  print_type: string;
  unit_price: string;
  tax_rate: string;
};

function toEditLines(quote: QuoteDetail): EditLine[] {
  return (quote.lines || []).map((l) => ({
    key: String(l.id ?? Math.random().toString(36).slice(2)),
    product_id: l.product_id != null ? String(l.product_id) : "",
    description: l.description || "",
    quantity: String(l.quantity ?? 1),
    size: l.size || "",
    color: l.color || "",
    print_type: l.print_type || "",
    unit_price: String(l.unit_price ?? 0),
    tax_rate: String(l.tax_rate ?? 0),
  }));
}

function emptyLine(): EditLine {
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
  };
}

export default function QuoteDetailPage() {
  const params = useParams();
  const router = useRouter();
  const id = Number(params.id);
  const [quote, setQuote] = useState<QuoteDetail | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [editing, setEditing] = useState(false);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const customerSearch = useCustomerSearch(customers, setCustomers);
  const productSearch = useProductSearch(products, setProducts);
  const [customerId, setCustomerId] = useState("");
  const [manualMode, setManualMode] = useState(false);
  const [manual, setManual] = useState<ManualCustomer>({ ...EMPTY_MANUAL });
  const [showConvert, setShowConvert] = useState(false);
  const [status, setStatus] = useState("Taslak");
  const [notes, setNotes] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [discount, setDiscount] = useState("0");
  const [lines, setLines] = useState<EditLine[]>([emptyLine()]);
  const [settings, setSettings] = useState<AppSettings | null>(null);

  const load = useCallback(async () => {
    setError("");
    try {
      const data = await apiFetch<QuoteDetail>(`/api/quotes/${id}`);
      setQuote(data);
      setCustomerId(data.customer_id != null ? String(data.customer_id) : "");
      setManualMode(data.customer_id == null && Boolean(data.is_manual_customer));
      setManual({
        name: data.manual_name || "",
        phone: data.manual_phone || "",
        email: data.manual_email || "",
        address: data.manual_address || "",
      });
      setStatus(data.status);
      setNotes(data.notes || "");
      setValidUntil(data.valid_until ? String(data.valid_until).slice(0, 10) : "");
      setDiscount(String(data.discount_amount ?? 0));
      setLines(toEditLines(data).length ? toEditLines(data) : [emptyLine()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Yükleme hatası");
    }
  }, [id]);

  useEffect(() => {
    if (Number.isFinite(id)) load();
  }, [id, load]);

  useEffect(() => {
    apiFetch<AppSettings>("/api/settings/app")
      .then(setSettings)
      .catch(() => setSettings(null));
  }, []);

  useEffect(() => {
    if (!editing) return;
    Promise.all([
      apiFetch<Customer[]>("/api/customers?limit=1000"),
      apiFetch<Product[]>("/api/products?active_only=true&limit=1000"),
    ])
      .then(([c, p]) => {
        setCustomers(c);
        setProducts(p);
      })
      .catch((e) => setError(e.message));
  }, [editing]);

  function startEdit() {
    if (!quote) return;
    setCustomerId(quote.customer_id != null ? String(quote.customer_id) : "");
    setManualMode(quote.customer_id == null && Boolean(quote.is_manual_customer));
    setManual({
      name: quote.manual_name || "",
      phone: quote.manual_phone || "",
      email: quote.manual_email || "",
      address: quote.manual_address || "",
    });
    setStatus(quote.status);
    setNotes(quote.notes || "");
    setValidUntil(quote.valid_until ? String(quote.valid_until).slice(0, 10) : "");
    setDiscount(String(quote.discount_amount ?? 0));
    setLines(toEditLines(quote).length ? toEditLines(quote) : [emptyLine()]);
    setEditing(true);
  }

  function cancelEdit() {
    setEditing(false);
    setError("");
    if (quote) {
      setLines(toEditLines(quote).length ? toEditLines(quote) : [emptyLine()]);
    }
  }

  async function saveEdit(e: FormEvent) {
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
    setBusy("save");
    try {
      const updated = await apiFetch<QuoteDetail>(`/api/quotes/${id}`, {
        method: "PUT",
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
      setQuote(updated);
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kayıt hatası");
    } finally {
      setBusy("");
    }
  }

  async function convert(mode?: ConvertMode) {
    setBusy("convert");
    setError("");
    try {
      const res = await apiFetch<{ order_id: number; order_number: string }>(
        `/api/quotes/${id}/convert`,
        { method: "POST", body: JSON.stringify(mode ? { mode } : {}) },
      );
      setShowConvert(false);
      await load();
      if (confirm(`Satış ${res.order_number} oluşturuldu. Satışa gitmek ister misiniz?`)) {
        router.push(`/orders/${res.order_id}`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Dönüşüm hatası");
    } finally {
      setBusy("");
    }
  }

  async function cancelQuote() {
    if (!confirm("Bu teklif silinsin mi? (Liste dışına alınır, Reddedildi olarak işaretlenir.)")) return;
    setBusy("cancel");
    try {
      await apiFetch(`/api/quotes/${id}`, { method: "DELETE" });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "İptal hatası");
    } finally {
      setBusy("");
    }
  }

  // ?edit=1 → düzenleme modunda aç (listeden Düzenle)
  const [autoEdit, setAutoEdit] = useState(false);
  useEffect(() => {
    if (typeof window !== "undefined" && new URLSearchParams(window.location.search).get("edit") === "1") {
      setAutoEdit(true);
    }
  }, []);
  useEffect(() => {
    if (autoEdit && quote && !editing && !quote.is_cancelled && quote.status !== "Siparişe Dönüştü" && quote.status !== "Reddedildi") {
      setAutoEdit(false);
      startEdit();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoEdit, quote]);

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

  if (!quote && !error) return <div className="text-slate-500">Yükleniyor…</div>;
  if (!quote) {
    return (
      <div>
        <p className="text-red-600 mb-4">{error}</p>
        <Link href="/quotes" className="text-baykus-600 hover:underline">
          ← Listeye dön
        </Link>
      </div>
    );
  }

  const canConvert =
    !quote.is_cancelled &&
    quote.status !== "Siparişe Dönüştü" &&
    quote.status !== "Reddedildi";
  const canEdit = canConvert;

  return (
    <div>
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href="/quotes" className="text-sm text-baykus-600 hover:underline">
            ← Teklifler
          </Link>
          <h1 className="text-2xl font-bold mt-2">{quote.quote_number}</h1>
          <p className="text-slate-500 text-sm">
            {quote.customer_name || "Müşteri yok"} ·{" "}
            <span
              className={`inline-flex rounded-full px-2.5 py-0.5 text-xs font-medium ${quoteStatusBadgeClass(quote.status)}`}
            >
              {quote.status}
            </span>
          </p>
        </div>
        <div className="flex flex-wrap gap-2 items-start">
          {canEdit && !editing && (
            <button
              type="button"
              disabled={!!busy}
              onClick={startEdit}
              className="rounded-lg border px-4 py-2 text-sm"
            >
              Düzenle
            </button>
          )}
          {editing && (
            <button type="button" onClick={cancelEdit} className="rounded-lg border px-4 py-2 text-sm">
              Düzenlemeyi İptal
            </button>
          )}
          {canConvert && !editing && (
            <button
              type="button"
              disabled={!!busy}
              onClick={() => setShowConvert(true)}
              className="rounded-lg bg-emerald-600 text-white px-4 py-2 text-sm"
            >
              Satışa Dönüştür
            </button>
          )}
          {canConvert && !editing && (
            <button
              type="button"
              disabled={!!busy}
              onClick={cancelQuote}
              className="rounded-lg border border-red-200 text-red-700 px-4 py-2 text-sm"
            >
              Sil
            </button>
          )}
        </div>
      </div>

      <QuotePdfActions
        className="mb-4"
        quoteId={quote.id}
        quoteNumber={quote.quote_number}
        total={Number(quote.total_amount)}
        validUntil={quote.valid_until}
        defaultPhone={quote.customer_phone || quote.manual_phone || ""}
        companyName={settings?.company_name || null}
      />

      {error && <div className="mb-4 rounded-lg bg-red-50 text-red-700 px-4 py-2 text-sm">{error}</div>}

      {showConvert && (
        <ConvertQuoteModal
          quoteNumber={quote.quote_number}
          manualName={quote.manual_name}
          isManual={quote.customer_id == null && Boolean(quote.is_manual_customer)}
          busy={busy === "convert"}
          onCancel={() => setShowConvert(false)}
          onConfirm={(mode) => void convert(mode)}
        />
      )}

      {quote.converted_order_id && (
        <div className="mb-4 rounded-lg bg-violet-50 text-violet-800 px-4 py-2 text-sm">
          Siparişe dönüştü:{" "}
          <Link href={`/orders/${quote.converted_order_id}`} className="underline font-medium">
            Sipariş #{quote.converted_order_id}
          </Link>
        </div>
      )}

      {editing ? (
        <form onSubmit={saveEdit} className="space-y-4">
          <div className="grid md:grid-cols-2 gap-4 rounded-xl border bg-white p-4 shadow-sm">
            <div className="text-sm">
              <div className="flex items-center justify-between">
                <span className="text-slate-500">{manualMode ? "Manuel müşteri" : "Müşteri Ara"}</span>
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
                <ManualCustomerFields
                  value={manual}
                  onChange={setManual}
                  inputClassName="w-full rounded-lg border px-3 py-2 text-sm"
                />
              ) : (
                <LiveSearchSelect
                  className="mt-1"
                  value={customerId}
                  onChange={(id) => setCustomerId(id)}
                  options={customerSearch.options}
                  fetchMatches={customerSearch.fetchMatches}
                  placeholder="Ad / telefon / firma…"
                  inputClassName="mt-0 w-full rounded-lg border px-3 py-2 text-sm"
                />
              )}
            </div>
            <label className="text-sm">
              <span className="text-slate-500">Durum</span>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
                className="mt-1 w-full rounded-lg border px-3 py-2"
              >
                {QUOTE_STATUSES.filter((s) => s !== "Siparişe Dönüştü").map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-sm">
              <span className="text-slate-500">Geçerlilik</span>
              <input
                type="date"
                value={validUntil}
                onChange={(e) => setValidUntil(e.target.value)}
                className="mt-1 w-full rounded-lg border px-3 py-2"
              />
            </label>
            <label className="text-sm">
              <span className="text-slate-500">İskonto (TL)</span>
              <input
                type="number"
                step="0.01"
                value={discount}
                onChange={(e) => setDiscount(e.target.value)}
                className="mt-1 w-full rounded-lg border px-3 py-2"
              />
            </label>
            <label className="text-sm md:col-span-2">
              <span className="text-slate-500">Notlar</span>
              <textarea
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                rows={2}
                className="mt-1 w-full rounded-lg border px-3 py-2"
              />
            </label>
          </div>

          <div className="rounded-xl border bg-white p-4 shadow-sm space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold text-sm">Satırlar</h2>
              <button
                type="button"
                onClick={() => setLines((prev) => [...prev, emptyLine()])}
                className="text-sm text-baykus-600"
              >
                + Satır
              </button>
            </div>
            {lines.map((line) => (
              <div key={line.key} className="grid md:grid-cols-6 gap-2 border-t pt-3">
                <LiveSearchSelect
                  className="md:col-span-2"
                  value={line.product_id}
                  placeholder="Ürün ara…"
                  options={productSearch.options}
                  fetchMatches={productSearch.fetchMatches}
                  inputClassName="rounded-lg border px-2 py-1.5 text-sm w-full"
                  onChange={(pid) => {
                    const prod = products.find((p) => String(p.id) === pid);
                    setLines((prev) =>
                      prev.map((l) =>
                        l.key === line.key
                          ? {
                              ...l,
                              product_id: pid,
                              description: prod?.name || l.description,
                              unit_price: prod ? String(prod.base_price ?? 0) : l.unit_price,
                            }
                          : l,
                      ),
                    );
                  }}
                />
                <input
                  placeholder="Açıklama"
                  value={line.description}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, description: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm md:col-span-2"
                  required
                />
                <input
                  type="number"
                  min={1}
                  value={line.quantity}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, quantity: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <input
                  type="number"
                  step="0.01"
                  value={line.unit_price}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, unit_price: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <input
                  type="number"
                  min={0}
                  max={100}
                  step="0.01"
                  placeholder="KDV %"
                  title="KDV %"
                  value={line.tax_rate}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, tax_rate: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <input
                  placeholder="Beden"
                  value={line.size}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, size: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <input
                  placeholder="Renk"
                  value={line.color}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, color: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <input
                  placeholder="Baskı"
                  value={line.print_type}
                  onChange={(e) =>
                    setLines((prev) =>
                      prev.map((l) => (l.key === line.key ? { ...l, print_type: e.target.value } : l)),
                    )
                  }
                  className="rounded-lg border px-2 py-1.5 text-sm"
                />
                <button
                  type="button"
                  onClick={() => setLines((prev) => prev.filter((l) => l.key !== line.key))}
                  className="text-xs text-red-600"
                >
                  Sil
                </button>
              </div>
            ))}
          </div>

          <div className="rounded-xl border bg-white p-4 shadow-sm">
            <h2 className="font-semibold text-sm mb-2">Genel Toplam</h2>
            <div className="ml-auto max-w-sm space-y-1 text-sm tabular-nums">
              <div className="flex justify-between"><span className="text-slate-500">Ara Toplam (KDV Hariç)</span><span>{formatMoney(calc.subtotal)}</span></div>
              <div className="flex justify-between"><span className="text-slate-500">Toplam İskonto</span><span>{formatMoney(calc.generalDiscount)}</span></div>
              {calc.taxByRate.map((t) => (
                <div key={t.rate} className="flex justify-between"><span className="text-slate-500">KDV %{formatRate(t.rate)}</span><span>{formatMoney(t.amount)}</span></div>
              ))}
              <div className="flex justify-between border-t pt-1 font-bold text-base"><span>Genel Toplam (KDV Dahil)</span><span>{formatMoney(calc.total)}</span></div>
            </div>
          </div>

          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy === "save"}
              className="rounded-lg bg-baykus-600 text-white px-4 py-2 text-sm"
            >
              Kaydet
            </button>
            <button type="button" onClick={cancelEdit} className="rounded-lg border px-4 py-2 text-sm">
              Vazgeç
            </button>
          </div>
        </form>
      ) : (
        <>
          {(quote.customer_name || quote.customer_phone) && (
            <div className="mb-4 rounded-xl border bg-white p-4 shadow-sm text-sm grid sm:grid-cols-2 gap-x-6 gap-y-1">
              <div>
                <span className="text-xs text-slate-500">Müşteri: </span>
                <strong>{quote.customer_name || "—"}</strong>
                {quote.is_manual_customer && (
                  <span className="ml-2 rounded bg-amber-100 text-amber-800 px-1.5 py-0.5 text-[10px]">Manuel · cari yok</span>
                )}
              </div>
              <div>
                <span className="text-xs text-slate-500">Telefon: </span>
                {quote.customer_phone || "—"}
              </div>
              {quote.customer_email && (
                <div>
                  <span className="text-xs text-slate-500">E-posta: </span>
                  {quote.customer_email}
                </div>
              )}
              {quote.customer_address && (
                <div>
                  <span className="text-xs text-slate-500">Adres: </span>
                  {quote.customer_address}
                </div>
              )}
            </div>
          )}

          <div className="grid md:grid-cols-4 gap-4 mb-6">
            <div className="rounded-xl border bg-white p-4 shadow-sm">
              <div className="text-xs text-slate-500">Ara Toplam (KDV Hariç)</div>
              <div className="text-lg font-semibold">{formatMoney(Number(quote.subtotal ?? 0))}</div>
            </div>
            <div className="rounded-xl border bg-white p-4 shadow-sm">
              <div className="text-xs text-slate-500">İskonto</div>
              <div className="text-lg font-semibold">{formatMoney(Number(quote.discount_amount))}</div>
            </div>
            <div className="rounded-xl border bg-white p-4 shadow-sm">
              <div className="text-xs text-slate-500">KDV</div>
              <div className="text-lg font-semibold">{formatMoney(Number(quote.tax_amount ?? 0))}</div>
            </div>
            <div className="rounded-xl border bg-white p-4 shadow-sm">
              <div className="text-xs text-slate-500">Genel Toplam (KDV Dahil)</div>
              <div className="text-lg font-semibold">{formatMoney(Number(quote.total_amount))}</div>
              <div className="text-[11px] text-slate-500 mt-0.5">Geçerlilik: {quote.valid_until ? formatTrDate(quote.valid_until) : "—"}</div>
            </div>
          </div>

          {quote.notes && (
            <div className="mb-6 rounded-xl border bg-white p-4 shadow-sm text-sm text-slate-700">
              <div className="text-xs text-slate-500 mb-1">Notlar</div>
              {quote.notes}
            </div>
          )}

          <div className="rounded-xl border bg-white shadow-sm overflow-hidden">
            <table className="min-w-full text-sm">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-4 py-3">Açıklama</th>
                  <th className="px-4 py-3">Adet</th>
                  <th className="px-4 py-3">Beden/Renk</th>
                  <th className="px-4 py-3">Baskı</th>
                  <th className="px-4 py-3">Birim</th>
                  <th className="px-4 py-3">KDV</th>
                  <th className="px-4 py-3">Tutar (KDV Hariç)</th>
                </tr>
              </thead>
              <tbody>
                {(quote.lines || []).map((line) => (
                  <tr key={line.id} className="border-t border-slate-100">
                    <td className="px-4 py-3">{line.description}</td>
                    <td className="px-4 py-3">{line.quantity}</td>
                    <td className="px-4 py-3">
                      {[line.size, line.color].filter(Boolean).join(" / ") || "—"}
                    </td>
                    <td className="px-4 py-3">{line.print_type || "—"}</td>
                    <td className="px-4 py-3 tabular-nums">{formatMoney(Number(line.unit_price))}</td>
                    <td className="px-4 py-3 tabular-nums">{Number(line.tax_rate || 0) > 0 ? "%" + formatRate(Number(line.tax_rate)) : "—"}</td>
                    <td className="px-4 py-3 tabular-nums">
                      {formatMoney(Number(line.line_total || 0))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {settings && (settings.teklif_sablon_sartlar_goster === "Evet" || settings.teklif_sablon_kapanis) && (
            <div className="mt-6 rounded-xl border bg-white p-5 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold text-sm">Teklif Şartları</h2>
                <Link href="/settings?tab=sablon" className="text-xs text-baykus-600 hover:underline">
                  Şablon Yönetimi →
                </Link>
              </div>
              {(settings.teklif_sablon_baslik || settings.teklif_sablon_alt_baslik) && (
                <div>
                  <div className="text-sm font-bold">{settings.teklif_sablon_baslik}</div>
                  {settings.teklif_sablon_alt_baslik && (
                    <div className="text-xs text-slate-500">{settings.teklif_sablon_alt_baslik}</div>
                  )}
                </div>
              )}
              {settings.teklif_sablon_sartlar_goster === "Evet" && settings.teklif_sablon_sartlar && (
                <pre className="whitespace-pre-wrap text-xs bg-slate-50 rounded-lg border px-3 py-2 font-sans">
{settings.teklif_sablon_sartlar}
                </pre>
              )}
              {settings.teklif_sablon_kapanis && (
                <p className="text-xs text-slate-700 italic">{settings.teklif_sablon_kapanis}</p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
