"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { FormEvent, Suspense, useEffect, useMemo, useRef, useState } from "react";
import {
  Customer,
  Product,
  ProductDetail,
  ProductVariant,
  apiFetch,
  formatMoney,
} from "@/lib/api";
import { displaySku } from "@/lib/productLabel";
import LiveSearchSelect, { useCustomerSearch, useProductSearch } from "@/components/LiveSearchSelect";
import PreviousPricesModal from "@/components/PreviousPricesModal";
import SplitPaymentRows, {
  SplitPaymentRow,
  rowsSum,
  rowsToPayload,
} from "@/components/SplitPaymentRows";
import { localToday } from "@/lib/dates";
import InvoiceTotalsFooter, { KDV_RATES } from "@/components/InvoiceTotalsFooter";
import BedelsizToggle, { useBedelsizPrices } from "@/components/BedelsizToggle";
import { DiscountType, computeInvoice, parseNum, r2 } from "@/lib/invoiceTotals";
import StockDetailFilters from "@/components/StockDetailFilters";
import {
  EMPTY_STOCK_FILTERS,
  StockFilterState,
  collectFacetOptions,
  filterStockRows,
} from "@/lib/stockFilters";

type SaleType = "perakende" | "yeni" | "kayitli" | "internet" | "teklif";

const SALE_TYPES: { id: SaleType; label: string; title: string }[] = [
  { id: "perakende", label: "Perakende", title: "Perakende Satış" },
  { id: "yeni", label: "Yeni Müşteri", title: "Yeni Müşteriye Satış" },
  { id: "kayitli", label: "Kayıtlı Müşteri", title: "Kayıtlı Müşteriye Satış" },
  { id: "internet", label: "İnternet Siparişi", title: "İnternet Siparişi" },
  { id: "teklif", label: "Teklif", title: "Teklif Girişi" },
];

const NET_CHANNELS = ["internet", "Trendyol", "Hepsiburada", "N11"] as const;
const PRINT_TYPES = ["", "DTF", "Sublimasyon", "Serigrafi", "Nakış", "Transfer", "UV"] as const;

type Line = {
  key: string;
  product_id: string;
  variant_id?: string;
  description: string;
  quantity: string;
  size: string;
  color: string;
  print_type: string;
  unit_price: string;
  /** Satır indirimi (₺) */
  discount: string;
  /** KDV oranı (%) */
  tax_rate: string;
  depo: string;
  line_note?: string;
  stock_qty?: number | null;
};

type Wh = { id: number; name: string; is_default?: boolean; is_active?: boolean };


function stockForVariantAtDepo(
  v: ProductVariant,
  depo: string,
  whStocks: Record<string, number>,
): number {
  const key = `${depo}::${v.id}`;
  if (Object.prototype.hasOwnProperty.call(whStocks, key)) {
    return Number(whStocks[key] ?? 0);
  }
  // Depot has other rows → missing variant = 0 at this warehouse (do not use ::0 total)
  const prefix = `${depo}::`;
  if (Object.keys(whStocks).some((k) => k.startsWith(prefix))) return 0;
  return Number(v.stock_qty ?? 0);
}


function emptyLine(): Line {
  return {
    key: Math.random().toString(36).slice(2),
    product_id: "",
    variant_id: "",
    description: "",
    quantity: "1",
    size: "",
    color: "",
    print_type: "",
    unit_price: "0",
    discount: "0",
    tax_rate: DEFAULT_SALE_KDV,
    depo: "Ana Depo",
    stock_qty: null,
  };
}

/** Ürünlerde KDV oranı alanı yok → satış satırı varsayılanı %0 */
const DEFAULT_SALE_KDV = "0";
const num = parseNum;

function normalizeType(raw: string | null): SaleType {
  const v = (raw || "kayitli").trim().toLowerCase();
  const map: Record<string, SaleType> = {
    perakende: "perakende",
    yeni: "yeni",
    yeni_musteri: "yeni",
    "yeni musteri": "yeni",
    kayitli: "kayitli",
    "kayitli musteri": "kayitli",
    internet: "internet",
    teklif: "teklif",
  };
  return map[v] || "kayitli";
}

function CreateSaleInner() {
  const router = useRouter();
  const search = useSearchParams();
  const mappedInitial = normalizeType(search.get("type"));

  const [saleType, setSaleType] = useState<SaleType>(mappedInitial);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const customerSearch = useCustomerSearch(customers, setCustomers);
  const productSearch = useProductSearch(products, setProducts);
  const productsRef = useRef(products);
  productsRef.current = products;
  const [customerId, setCustomerId] = useState("");
  const createdCustomerRef = useRef<{ id: number; name: string } | null>(null);
  const submittingRef = useRef(false);
  const [newName, setNewName] = useState("");
  const [newPhone, setNewPhone] = useState("");
  const [newCompany, setNewCompany] = useState("");
  const [channel, setChannel] = useState<string>("internet");
  const [notes, setNotes] = useState("");
  const [saleDate, setSaleDate] = useState(() => localToday());
  const [dueDate, setDueDate] = useState("");
  // Kayıtlı müşteri: varsayılan veresiye = satış faturası / cari borç
  // (kapora yok, kasa/banka yok, cari borç, stok↓, durum Teslim Edildi).
  // Direkt satışlarda kapora 0 da satış faturasıdır (Sipariş Alındı kalmaz).
  const [veresiye, setVeresiye] = useState(mappedInitial === "kayitli");
  const [bedelsiz, setBedelsiz] = useState(false);
  const [payRows, setPayRows] = useState<SplitPaymentRow[]>([]);
  const [lines, setLines] = useState<Line[]>([emptyLine()]);
  const bedelsizPrices = useBedelsizPrices<Line>(lines, setLines, ["unit_price", "discount"]);
  const bedelsizActive = bedelsiz && saleType !== "teklif";
  const [warehouses, setWarehouses] = useState<Wh[]>([]);
  const [variantPick, setVariantPick] = useState<{
    lineKey: string;
    product: Product;
    detail: ProductDetail;
    variants: ProductVariant[];
    depo: string;
    whStocks: Record<string, number>;
  } | null>(null);
  const [pickFilters, setPickFilters] = useState<StockFilterState>({ ...EMPTY_STOCK_FILTERS });
  const [prevPrices, setPrevPrices] = useState<{ lineKey: string; productId: number; productName: string } | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    setSaleType(normalizeType(search.get("type")));
  }, [search]);

  // Tip değişince: kayıtlı → veresiye açık; perakende/yeni → kapora alanı hazır
  useEffect(() => {
    setVeresiye(saleType === "kayitli");
    setPayRows([]);
  }, [saleType]);

  useEffect(() => {
    Promise.all([
      apiFetch<Customer[]>("/api/customers?limit=1000"),
      apiFetch<Product[]>("/api/products?active_only=true&limit=1000"),
      apiFetch<Wh[]>("/api/stock/warehouses?active=true").catch(() => [] as Wh[]),
    ])
      .then(([c, p, w]) => {
        setCustomers(c);
        setProducts(p);
        setWarehouses(w || []);
      })
      .catch((e) => setError(e instanceof Error ? e.message : "Yükleme hatası"));
  }, []);

  const selectedCustomer = useMemo(
    () => customers.find((c) => String(c.id) === customerId) || null,
    [customers, customerId],
  );

  async function loadWhStocks(productId: number): Promise<Record<string, number>> {
    const map: Record<string, number> = {};
    await Promise.all(
      warehouses.map(async (w) => {
        try {
          const rows = await apiFetch<{ product_id: number; variant_id: number | null; stock_qty: number }[]>(
            `/api/stock/warehouses/${w.id}/stock`,
          );
          for (const r of rows) {
            if (r.product_id === productId) {
              const key = `${w.name}::${r.variant_id ?? 0}`;
              map[key] = r.stock_qty;
              map[`${w.name}::0`] = (map[`${w.name}::0`] || 0) + r.stock_qty;
            }
          }
        } catch {
          /* ignore */
        }
      }),
    );
    return map;
  }

  async function applyProductToLine(lineKey: string, pid: string) {
    let prod = productsRef.current.find((p) => String(p.id) === pid) || null;
    if (!pid) {
      updateLine(lineKey, {
        product_id: "",
        variant_id: "",
        description: "",
        unit_price: "0",
        stock_qty: null,
        size: "",
        color: "",
      });
      return;
    }
    if (!prod) {
      try {
        const fetched = await apiFetch<ProductDetail>(`/api/products/${pid}`);
        prod = fetched;
        if (!productsRef.current.some((p) => p.id === fetched.id)) {
          const next = [...productsRef.current, fetched];
          productsRef.current = next;
          setProducts(next);
        }
      } catch {
        return;
      }
    }
    if (!prod) return;
    const defaultDepo =
      prod.warehouse ||
      warehouses.find((w) => w.is_default)?.name ||
      warehouses[0]?.name ||
      "Ana Depo";
    try {
      const detail = await apiFetch<ProductDetail>(`/api/products/${pid}`);
      const variants = detail.variants || [];
      const depo = detail.warehouse || defaultDepo;
      const whStocks = await loadWhStocks(Number(pid));
      if (variants.length > 1) {
        setPickFilters({ ...EMPTY_STOCK_FILTERS });
        setVariantPick({ lineKey, product: prod, detail, variants, depo, whStocks });
        updateLine(lineKey, {
          product_id: pid,
          description: prod.name,
          unit_price: String(prod.base_price ?? 0),
          depo,
          stock_qty: prod.stock_qty ?? null,
        });
        return;
      }
      if (variants.length === 1) {
        const v = variants[0]!;
        const stock = stockForVariantAtDepo(v, depo, whStocks);
        updateLine(lineKey, {
          product_id: pid,
          variant_id: String(v.id),
          description: prod.name,
          size: v.size || "",
          color: v.color || "",
          print_type: v.print_type || "",
          unit_price: String(v.price ?? prod.base_price ?? 0),
          depo,
          stock_qty: stock,
        });
        return;
      }
      updateLine(lineKey, {
        product_id: pid,
        variant_id: "",
        description: detail.name || prod.name,
        unit_price: String(detail.base_price ?? prod.base_price ?? 0),
        depo,
        stock_qty: whStocks[`${depo}::0`] ?? detail.stock_qty ?? prod.stock_qty ?? null,
      });
    } catch {
      updateLine(lineKey, {
        product_id: pid,
        description: prod.name,
        unit_price: String(prod.base_price ?? 0),
        depo: defaultDepo,
        stock_qty: prod.stock_qty ?? null,
      });
    }
  }

  function confirmVariant(v: ProductVariant, depoOverride?: string) {
    if (!variantPick) return;
    const depo = depoOverride || variantPick.depo;
    const stock = stockForVariantAtDepo(v, depo, variantPick.whStocks);
    updateLine(variantPick.lineKey, {
      product_id: String(variantPick.product.id),
      variant_id: String(v.id),
      description: variantPick.product.name,
      size: v.size || "",
      color: v.color || "",
      print_type: v.print_type || "",
      unit_price: String(v.price ?? variantPick.product.base_price ?? 0),
      depo,
      stock_qty: stock,
    });
    setVariantPick(null);
  }

  const [discType, setDiscType] = useState<DiscountType>("amount");
  const [discValue, setDiscValue] = useState("0");
  const isQuoteType = saleType === "teklif";
  const calc = useMemo(
    () =>
      computeInvoice(
        lines.map((l) => ({
          qty: num(l.quantity),
          price: bedelsizActive ? 0 : num(l.unit_price),
          discount: bedelsizActive ? 0 : num(l.discount),
          // Teklifte KDV yok (teklif modeli vergisiz)
          rate: isQuoteType ? 0 : num(l.tax_rate),
        })),
        discType,
        num(discValue),
      ),
    [lines, discType, discValue, isQuoteType],
  );
  /** Vergiler dahil genel toplam (tahsilat / cari borç bununla eşleşir) */
  const linesTotal = calc.total;

  function setRateAll(value: string) {
    setLines((prev) => prev.map((l) => ({ ...l, tax_rate: value })));
  }

  const payAmountNum = veresiye ? 0 : rowsSum(payRows);
  const remaining = Math.max(0, linesTotal - payAmountNum);


  function updateLine(key: string, patch: Partial<Line>) {
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  }

  async function ensureCustomerId(): Promise<number | null> {
    if (saleType === "perakende") return customerId ? Number(customerId) : null;
    if (saleType === "yeni") {
      if (!newName.trim()) throw new Error("Yeni müşteri adı gerekli");
      // Satış kaydı hata verip tekrar denenirse aynı müşteri ikinci kez açılmasın
      if (createdCustomerRef.current && createdCustomerRef.current.name === newName.trim()) {
        return createdCustomerRef.current.id;
      }
      const created = await apiFetch<{ id: number }>("/api/customers", {
        method: "POST",
        body: JSON.stringify({
          name: newName.trim(),
          phone: newPhone.trim() || null,
          company: newCompany.trim() || null,
          is_active: true,
          opening_balance: 0,
        }),
      });
      createdCustomerRef.current = { id: created.id, name: newName.trim() };
      return created.id;
    }
    if (saleType === "kayitli") {
      if (!customerId) throw new Error("Kayıtlı müşteri seçin");
      return Number(customerId);
    }
    if (saleType === "internet" || saleType === "teklif") {
      return customerId ? Number(customerId) : null;
    }
    return null;
  }

  function buildLinesPayload() {
    const payload = lines
      .filter((l) => l.description.trim())
      .map((l) => ({
        product_id: l.product_id ? Number(l.product_id) : null,
        variant_id: l.variant_id ? Number(l.variant_id) : null,
        description: l.description.trim(),
        quantity: Math.max(1, Math.round(num(l.quantity)) || 1),
        size: l.size || null,
        color: l.color || null,
        print_type: l.print_type || null,
        unit_price: bedelsizActive ? 0 : Math.max(0, num(l.unit_price)),
        discount_rate: 0,
        discount_amount: Math.max(0, num(l.discount)),
        tax_rate: saleType === "teklif" ? 0 : r2(Math.min(100, Math.max(0, num(l.tax_rate)))),
        warehouse: l.depo || null,
        line_note: (l.line_note || "").trim() || null,
      }));
    if (!payload.length) throw new Error("En az bir ürün satırı gerekli");
    for (const l of lines) {
      const r = num(l.tax_rate);
      if (l.description.trim() && (r < 0 || r > 100)) throw new Error(`${l.description}: KDV oranı 0–100 olmalı`);
    }
    if (num(discValue) < 0 || (discType === "percent" && num(discValue) > 100)) {
      throw new Error("Genel indirim geçersiz (yüzde 0–100, tutar negatif olamaz)");
    }
    return payload;
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    // Çift tıklama / Enter tekrarında ikinci satış oluşmasın
    if (submittingRef.current) return;
    submittingRef.current = true;
    setError("");
    setMsg("");
    setBusy(true);
    try {
      const payloadLines = buildLinesPayload();
      const cid = await ensureCustomerId();
      const amount = veresiye || bedelsizActive ? 0 : rowsSum(payRows);
      const payments = veresiye || bedelsizActive ? [] : rowsToPayload(payRows);
      if (!veresiye && !bedelsizActive && amount > 0 && payments.length === 0) {
        throw new Error("Ödeme/tahsilat için kasa/hesap seçin veya tutarı girin.");
      }
      if (!veresiye && !bedelsizActive && payments.length > 0 && Math.abs(rowsSum(payRows) - amount) > 0.02) {
        throw new Error("Ödeme satırları toplamı tutarsız.");
      }
      const isQuote = saleType === "teklif";

      if (isQuote) {
        const created = await apiFetch<{ id: number }>("/api/quotes", {
          method: "POST",
          body: JSON.stringify({
            customer_id: cid,
            status: "Taslak",
            notes: notes || null,
            valid_until: dueDate || null,
            // Teklif modeli ₺ genel iskonto tutar; % ise hesaplanan tutar gönderilir
            discount_amount: calc.generalDiscount,
            lines: payloadLines.map(({ tax_rate: _t, ...rest }) => rest),
          }),
        });
        setMsg("Teklif kaydedildi");
        router.push(`/quotes/${created.id}`);
        return;
      }

      // Direkt satış (perakende / yeni / kayıtlı) = satış faturası → her zaman Teslim Edildi.
      // İnternet = sipariş iş akışı (kapora yoksa Sipariş Alındı kalabilir).
      const isDirectInvoice = saleType === "perakende" || saleType === "yeni" || saleType === "kayitli";
      const orderChannel =
        saleType === "internet"
          ? channel || "internet"
          : saleType === "perakende"
            ? // Perakendede cari seçildiyse satış o müşterinin faturasıdır (perakende değil)
              cid
              ? "kayıtlı müşteri"
              : "perakende"
            : saleType === "yeni"
              ? "yeni müşteri"
              : saleType === "kayitli"
                ? "kayıtlı müşteri"
                : "mağaza";

      // Unpaid (veresiye veya kapora 0) → cari borç only; paid → kasa/banka + cari.
      const paidNow = !veresiye && amount > 0;
      const unpaidInvoice = isDirectInvoice && !paidNow;
      const delivered = isDirectInvoice || paidNow || veresiye;
      const created = await apiFetch<{ id: number }>("/api/orders", {
        method: "POST",
        body: JSON.stringify({
          customer_id: cid,
          status: delivered ? "Teslim Edildi" : "Sipariş Alındı",
          notes: notes || null,
          channel: orderChannel,
          design_status: delivered ? "Onaylandı" : "Bekliyor",
          due_date: dueDate || null,
          delivery_date: delivered ? saleDate || dueDate || localToday() : null,
          movement_date: saleDate || localToday(),
          deposit_amount: amount > 0 ? amount : 0,
          discount_type: discType,
          discount_value: Math.max(0, num(discValue)),
          lines: payloadLines,
          payments: payments.length ? payments : undefined,
          is_free: bedelsizActive,
        }),
      });

      setMsg(
        unpaidInvoice || veresiye
          ? "Satış faturası · Teslim Edildi · cari borç + stok↓ · kasa/banka yok (tahsilat sonra)"
          : paidNow
            ? "Satış faturası · Teslim Edildi · stok↓ · tahsilat bu satışla kasa/banka + cariye işlendi (ayrıca Tahsilat Al girmeyin)"
            : "Sipariş kaydedildi · Sipariş Alındı · açık iş akışı (henüz teslim değil)",
      );
      router.push(delivered && cid ? `/customers/${cid}` : `/orders/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Kayıt hatası");
      submittingRef.current = false;
    } finally {
      setBusy(false);
    }
  }

  const numCls = "bk-input py-0.5 tabular-nums text-right";
  const meta = SALE_TYPES.find((t) => t.id === saleType) || SALE_TYPES[2];

  return (
    <div className="space-y-3 max-w-5xl">
      <div>
        <h2 className="text-base font-bold">{meta.title}</h2>
        <p className="text-xs text-baykus-muted">
          Satış / Sipariş › {meta.title} · masaüstü hızlı satış diyaloğu
        </p>
      </div>

      {error && <div className="rounded bg-red-50 text-red-700 px-3 py-2 text-sm">{error}</div>}
      {msg && <div className="rounded bg-emerald-50 text-emerald-800 px-3 py-2 text-sm">{msg}</div>}

      <form onSubmit={onSubmit} data-baykus-save className="space-y-3">
        <fieldset className="rounded border bg-white px-3 py-3">
          <legend className="px-1 text-xs font-semibold">Satış Bilgileri</legend>
          <div className="flex flex-wrap gap-2 mb-3">
            {SALE_TYPES.map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => {
                  setSaleType(t.id);
                  router.replace(`/sales/create?type=${t.id}`);
                }}
                className={`rounded px-3 py-1.5 text-xs font-semibold border ${
                  saleType === t.id
                    ? "bg-baykus-primary text-white border-baykus-primary"
                    : "bg-white text-baykus-text border-baykus-line hover:bg-baykus-bg"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          <div className="grid md:grid-cols-2 gap-3">
            {saleType === "yeni" ? (
              <>
                <div>
                  <label className="block text-[11px] text-baykus-muted mb-0.5">Müşteri *</label>
                  <input className="bk-input" value={newName} onChange={(e) => setNewName(e.target.value)} required />
                </div>
                <div>
                  <label className="block text-[11px] text-baykus-muted mb-0.5">Telefon</label>
                  <input className="bk-input" value={newPhone} onChange={(e) => setNewPhone(e.target.value)} />
                </div>
                <div className="md:col-span-2">
                  <label className="block text-[11px] text-baykus-muted mb-0.5">Firma</label>
                  <input className="bk-input" value={newCompany} onChange={(e) => setNewCompany(e.target.value)} />
                </div>
                <p className="md:col-span-2 text-[11px] text-slate-500">
                  Yeni müşteri kaydı oluşturulur; satış cari + stok + kapora finans hareketi yazar.
                </p>
              </>
            ) : saleType === "kayitli" ? (
              <>
                <div className="md:col-span-2">
                  <label className="block text-[11px] text-baykus-muted mb-0.5">Müşteri Ara *</label>
                  <LiveSearchSelect
                    value={customerId}
                    onChange={(id) => setCustomerId(id)}
                    options={customerSearch.options}
                    fetchMatches={customerSearch.fetchMatches}
                    placeholder="Ad / telefon / firma… örn. fero"
                    required
                    className="max-w-lg"
                  />
                  {selectedCustomer && (
                    <div className="mt-2 text-xs text-baykus-muted">
                      Tel: {selectedCustomer.phone || "—"} · Bakiye:{" "}
                      <strong className="tabular-nums">{formatMoney(Number(selectedCustomer.balance || 0))}</strong>
                      {" · "}
                      <Link href={`/customers/${selectedCustomer.id}`} className="text-baykus-primary hover:underline">
                        Cari kartı
                      </Link>
                    </div>
                  )}
                </div>
              </>
            ) : saleType === "perakende" ? (
              <div className="md:col-span-2 text-sm text-baykus-muted">
                Perakende satış — müşteri isteğe bağlı (fihrist için önerilir).
                <label className="block text-[11px] text-baykus-muted mt-2 mb-0.5">Müşteri Ara</label>
                <LiveSearchSelect
                  value={customerId}
                  onChange={(id) => setCustomerId(id)}
                  options={customerSearch.options}
                  fetchMatches={customerSearch.fetchMatches}
                  placeholder="Ad / telefon / firma…"
                  className="max-w-md"
                />
              </div>
            ) : (
              <div className="md:col-span-2">
                <label className="block text-[11px] text-baykus-muted mb-0.5">
                  {saleType === "teklif" ? "Müşteri Ara (opsiyonel)" : "Müşteri Ara"}
                </label>
                <LiveSearchSelect
                  value={customerId}
                  onChange={(id) => setCustomerId(id)}
                  options={customerSearch.options}
                  fetchMatches={customerSearch.fetchMatches}
                  placeholder="Ad / telefon / firma…"
                  className="max-w-lg"
                />
              </div>
            )}

            {saleType === "internet" && (
              <div>
                <label className="block text-[11px] text-baykus-muted mb-0.5">Kanal</label>
                <select className="bk-input" value={channel} onChange={(e) => setChannel(e.target.value)}>
                  {NET_CHANNELS.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {saleType !== "teklif" && (
              <div>
                <label className="block text-[11px] text-baykus-muted mb-0.5">İşlem tarihi</label>
                <input
                  type="date"
                  className="bk-input"
                  value={saleDate}
                  onChange={(e) => setSaleDate(e.target.value)}
                />
              </div>
            )}
            <div>
              <label className="block text-[11px] text-baykus-muted mb-0.5">
                {saleType === "teklif" ? "Geçerlilik" : "Teslim tarihi"}
              </label>
              <input type="date" className="bk-input" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />
            </div>
            <div>
              <label className="block text-[11px] text-baykus-muted mb-0.5">Not / Baskı</label>
              <input className="bk-input" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          </div>
        </fieldset>

        <fieldset className="rounded border bg-white px-3 py-3 space-y-2">
          <legend className="px-1 text-xs font-semibold">Ürün / Hizmet</legend>
          <div className="flex flex-wrap items-center gap-2">
            <LiveSearchSelect
              value=""
              clearOnSelect
              options={productSearch.options}
              fetchMatches={productSearch.fetchMatches}
              placeholder="Ürün ara…"
              className="max-w-xs min-w-[220px]"
              onChange={(id) => {
                if (!id) return;
                const empty = lines.find((l) => !l.product_id);
                if (empty) {
                  void applyProductToLine(empty.key, id);
                  return;
                }
                const line = emptyLine();
                setLines((prev) => [...prev, line]);
                void applyProductToLine(line.key, id);
              }}
            />
            <button type="button" className="bk-btn bk-btn-ghost text-xs" onClick={() => setLines((p) => [...p, emptyLine()])}>
              Ürün ekle
            </button>
          </div>
          <div className="bk-table-wrap">
            <table className="bk-table">
              <thead>
                <tr>
                  <th>Ürün</th>
                  <th>Ürün Adı</th>
                  <th>Açıklama</th>
                  <th>Beden</th>
                  <th>Renk</th>
                  <th>Depo</th>
                  <th>Baskı</th>
                  <th className="text-right">Adet</th>
                  <th className="text-right">Birim Fiyat</th>
                  <th className="text-right">İndirim ₺</th>
                  {!isQuoteType && <th className="text-right">KDV %</th>}
                  {!isQuoteType && <th className="text-right">KDV Tutarı</th>}
                  <th className="text-right" title="Adet × Birim Fiyat − İndirim (KDV hariç)">Tutar</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {lines.map((line, i) => {
                  const lc = calc.lines[i];
                  return (
                    <tr key={line.key}>
                      <td className="min-w-[160px]">
                        <LiveSearchSelect
                          value={line.product_id}
                          options={productSearch.options}
                          fetchMatches={productSearch.fetchMatches}
                          placeholder="Ürün ara…"
                          onChange={(id) => {
                            void applyProductToLine(line.key, id);
                          }}
                        />
                        {line.stock_qty != null && (
                          <div
                            className={`text-[10px] mt-0.5 ${
                              Number(line.stock_qty) < Number(line.quantity) ? "text-red-600" : "text-baykus-muted"
                            }`}
                          >
                            Stok: {line.stock_qty}
                          </div>
                        )}
                      </td>
                      <td>
                        <input
                          className="bk-input min-w-[120px]"
                          value={line.description}
                          onChange={(e) => updateLine(line.key, { description: e.target.value })}
                          required
                        />
                      </td>
                      <td>
                        <input
                          className="bk-input min-w-[140px]"
                          value={line.line_note || ""}
                          maxLength={2000}
                          placeholder="Örn. 45x60 ön baskı"
                          onChange={(e) => updateLine(line.key, { line_note: e.target.value })}
                        />
                      </td>
                      <td>
                        <input className="bk-input w-16" value={line.size} onChange={(e) => updateLine(line.key, { size: e.target.value })} />
                      </td>
                      <td>
                        <input className="bk-input w-20" value={line.color} onChange={(e) => updateLine(line.key, { color: e.target.value })} />
                      </td>
                      <td>
                        <select
                          className="bk-input w-28"
                          value={line.depo}
                          onChange={(e) => {
                            const depo = e.target.value;
                            updateLine(line.key, { depo });
                            if (line.product_id) {
                              void (async () => {
                                const map = await loadWhStocks(Number(line.product_id));
                                const vid = line.variant_id ? Number(line.variant_id) : 0;
                                updateLine(line.key, {
                                  depo,
                                  stock_qty: map[`${depo}::${vid}`] ?? map[`${depo}::0`] ?? line.stock_qty,
                                });
                              })();
                            }
                          }}
                        >
                          {(warehouses.length ? warehouses.map((w) => w.name) : [line.depo || "Ana Depo"]).map((n) => (
                            <option key={n} value={n}>
                              {n}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <select className="bk-input w-28" value={line.print_type} onChange={(e) => updateLine(line.key, { print_type: e.target.value })}>
                          {PRINT_TYPES.map((pt) => (
                            <option key={pt || "empty"} value={pt}>
                              {pt || "—"}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <input
                          className={`${numCls} w-14`}
                          inputMode="numeric"
                          value={line.quantity}
                          onChange={(e) => updateLine(line.key, { quantity: e.target.value })}
                        />
                      </td>
                      <td>
                        <div className="flex flex-col gap-0.5">
                          <input
                            className={`${numCls} w-24 disabled:bg-slate-100`}
                            inputMode="decimal"
                            value={bedelsizActive ? "0" : line.unit_price}
                            disabled={bedelsizActive}
                            title={bedelsizActive ? "Bedelsiz satış — fiyat 0" : undefined}
                            onChange={(e) => updateLine(line.key, { unit_price: e.target.value })}
                          />
                          {line.product_id && (
                            <button
                              type="button"
                              className="text-[10px] text-[#0f766e] hover:underline text-left whitespace-nowrap"
                              title="Önceki Fiyatlar"
                              onClick={() =>
                                setPrevPrices({
                                  lineKey: line.key,
                                  productId: Number(line.product_id),
                                  productName: line.description || "",
                                })
                              }
                            >
                              ↶ Önceki fiyatlar
                            </button>
                          )}
                        </div>
                      </td>
                      <td>
                        <input
                          className={`${numCls} w-16`}
                          inputMode="decimal"
                          value={line.discount}
                          onFocus={(e) => e.target.select()}
                          onChange={(e) => updateLine(line.key, { discount: e.target.value })}
                        />
                      </td>
                      {!isQuoteType && (
                        <td>
                          <input
                            className={`${numCls} w-14`}
                            inputMode="decimal"
                            list="bk-sale-kdv-rates"
                            title="KDV oranı (%)"
                            value={line.tax_rate}
                            onFocus={(e) => e.target.select()}
                            onChange={(e) => updateLine(line.key, { tax_rate: e.target.value })}
                          />
                        </td>
                      )}
                      {!isQuoteType && (
                        <td className="tabular-nums text-xs text-right text-baykus-muted whitespace-nowrap">
                          {formatMoney(lc?.tax ?? 0)}
                        </td>
                      )}
                      <td className="tabular-nums text-xs font-semibold text-right whitespace-nowrap">
                        {formatMoney(lc?.net ?? 0)}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="text-red-600 text-xs hover:underline"
                          onClick={() => setLines((prev) => (prev.length <= 1 ? prev : prev.filter((l) => l.key !== line.key)))}
                        >
                          Sil
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <datalist id="bk-sale-kdv-rates">
            {KDV_RATES.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
          {/* Fatura altı toplamlar */}
          <InvoiceTotalsFooter
            calc={calc}
            discType={discType}
            discValue={discValue}
            onDiscType={setDiscType}
            onDiscValue={setDiscValue}
            onRateAll={setRateAll}
            lineCount={lines.length}
            hideTax={isQuoteType}
            paid={isQuoteType ? undefined : payAmountNum}
            paidLabel="Tahsilat"
            remainingLabel={veresiye ? "Kalan (Cari Borç)" : "Kalan"}
          />
        </fieldset>

        {saleType !== "teklif" && (
          <fieldset className="rounded border bg-white px-3 py-3 space-y-3">
            <legend className="px-1 text-xs font-semibold">Ödeme / Tahsilat</legend>
            <BedelsizToggle
              kind="satis"
              checked={bedelsiz}
              onChange={(v) => {
                bedelsizPrices.apply(v);
                setBedelsiz(v);
                if (v) setPayRows([]);
              }}
            />
            {!bedelsiz && (
            <>
            <label className="inline-flex items-center gap-2 text-xs font-medium">
              <input
                type="checkbox"
                checked={veresiye}
                onChange={(e) => setVeresiye(e.target.checked)}
              />
              Veresiye / sonra tahsilat (satış faturası · kapora yok · kasa/banka yok · cari borç + stok↓)
            </label>
            {!veresiye && (
              <SplitPaymentRows
                expectedTotal={linesTotal}
                mode="tahsilat"
                autoFill={false}
                dense
                onChange={setPayRows}
              />
            )}
            <div className="text-xs space-y-0.5">
              <div>
                Genel Toplam (KDV dahil): <strong className="tabular-nums">{formatMoney(linesTotal)}</strong>
                {" · "}
                Tahsilat:{" "}
                <strong className="tabular-nums text-emerald-700">
                  {veresiye ? "0,00 ₺" : formatMoney(payAmountNum)}
                </strong>
                {" · "}
                Kalan: <strong className="tabular-nums text-red-700">{formatMoney(remaining)}</strong>
              </div>
              <div className="text-[10px] text-baykus-muted">
                {saleType === "internet"
                  ? veresiye
                    ? "Veresiye → Teslim Edildi · cari borç + stok↓ · kasa/banka yok"
                    : payAmountNum <= 0
                      ? "Kapora yok → Sipariş Alındı (internet sipariş iş akışı)"
                      : "Kapora > 0 → kasa/banka tahsilat + Teslim Edildi"
                  : veresiye || payAmountNum <= 0
                    ? "Satış faturası · Teslim Edildi · ödeme yok → cari borç + stok↓ · kasa/banka yok (tahsilatı sonra girin)"
                    : "Satış faturası · Teslim Edildi · girilen tutar tahsilat olarak kasa/banka + cariye işlenir — cari kartta ayrıca Tahsilat Al girmeyin"}
              </div>
            </div>
            </>
            )}
          </fieldset>
        )}

        <div className="flex flex-wrap gap-2">
          <button type="submit" disabled={busy} className="bk-btn bk-btn-primary" style={{ background: "#198754" }}>
            {busy ? "Kaydediliyor…" : saleType === "teklif" ? "Teklifi Kaydet" : "Satışı Kaydet"}
          </button>
          <Link href="/sales" className="bk-btn bk-btn-ghost">
            Vazgeç
          </Link>
        </div>
      </form>

      {variantPick && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="w-full max-w-md rounded-xl bg-white shadow-xl border border-slate-200">
            <div className="px-4 py-3 border-b flex items-center justify-between">
              <div>
                <div className="text-sm font-bold">Varyant / Depo Seç</div>
                <div className="text-xs text-baykus-muted">{variantPick.product.name}</div>
              </div>
              <button type="button" className="text-slate-500 hover:text-slate-800 text-lg leading-none" onClick={() => setVariantPick(null)}>
                ×
              </button>
            </div>
            <div className="px-4 py-2 border-b">
              <label className="text-[11px] text-baykus-muted">Depo</label>
              <select
                className="bk-input w-full mt-0.5"
                value={variantPick.depo}
                onChange={(e) => setVariantPick({ ...variantPick, depo: e.target.value })}
              >
                {(warehouses.length ? warehouses.map((w) => w.name) : [variantPick.depo]).map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </div>
            {(() => {
              const withStock = variantPick.variants.map((v) => ({
                ...v,
                stock_qty: stockForVariantAtDepo(v, variantPick.depo, variantPick.whStocks),
                warehouse: variantPick.depo,
              }));
              const facets = {
                ...collectFacetOptions(withStock),
                warehouses: warehouses.length
                  ? warehouses.map((w) => w.name)
                  : [variantPick.depo].filter(Boolean),
              };
              const filtered = filterStockRows(withStock, {
                ...pickFilters,
                warehouse: "", // depo already chosen above
              });
              return (
                <>
                  <StockDetailFilters
                    compact
                    hideWarehouse
                    value={pickFilters}
                    onChange={setPickFilters}
                    facets={facets}
                  />
                  <div className="max-h-72 overflow-auto p-2 space-y-1">
                    {!filtered.length ? (
                      <p className="text-sm text-baykus-muted px-2 py-6 text-center">
                        Filtrelere uyan / stoğu olan varyant yok.
                      </p>
                    ) : (
                      filtered.map((v) => {
                        const stock = Number(v.stock_qty || 0);
                        return (
                          <button
                            key={v.id}
                            type="button"
                            onClick={() => confirmVariant(v)}
                            className="w-full text-left rounded-lg border border-slate-200 px-3 py-2 hover:border-baykus-primary hover:bg-sky-50 transition"
                          >
                            <div className="text-sm font-medium">
                              {[v.color, v.size, v.print_type, v.name].filter(Boolean).join(" / ") ||
                                displaySku(v.sku) ||
                                `Varyant #${v.id}`}
                            </div>
                            <div className="text-xs text-baykus-muted flex justify-between mt-0.5">
                              <span>
                                Stok ({variantPick.depo}): {stock}
                              </span>
                              <span className="font-semibold text-baykus-text">
                                {formatMoney(Number(v.price || 0))}
                              </span>
                            </div>
                          </button>
                        );
                      })
                    )}
                  </div>
                </>
              );
            })()}
          </div>
        </div>
      )}

      {prevPrices && (
        <PreviousPricesModal
          productId={prevPrices.productId}
          productName={prevPrices.productName}
          customerName={customers.find((c) => String(c.id) === String(customerId))?.name}
          onClose={() => setPrevPrices(null)}
          onPickPrice={(price) => {
            updateLine(prevPrices.lineKey, { unit_price: String(price) });
            setPrevPrices(null);
          }}
        />
      )}
    </div>
  );
}
export default function CreateSalePage() {
  return (
    <Suspense fallback={<div className="text-sm text-baykus-muted p-4">Yükleniyor…</div>}>
      <CreateSaleInner />
    </Suspense>
  );
}
