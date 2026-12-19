"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import {
  Product,
  ProductDetail,
  ProductVariant,
  PurchaseDetail,
  Supplier,
  apiFetch,
  formatMoney,
} from "@/lib/api";
import { localToday } from "@/lib/dates";
import LiveSearchSelect, { useProductSearch, useSupplierSearch } from "@/components/LiveSearchSelect";
import SplitPaymentRows, { SplitPaymentRow, rowsSum, rowsToPayload } from "@/components/SplitPaymentRows";
import InvoiceTotalsFooter, { KDV_RATES } from "@/components/InvoiceTotalsFooter";
import BedelsizToggle, { useBedelsizPrices } from "@/components/BedelsizToggle";
import {
  DiscountType,
  computeInvoice,
  distribute,
  formatRate,
  parseNum,
  r2,
} from "@/lib/invoiceTotals";

const DEFAULT_KDV = "20";

type Line = {
  key: string;
  product_id: number | null;
  variant_id: number | null;
  urun: string;
  secenek: string;
  variants: ProductVariant[];
  depo: string;
  miktar: string;
  birim: string;
  /** KDV oranı (%) — tutar değil */
  kdv: string;
  indirim: string;
  not: string;
  /** Eski alıştan gelen satır: başlıkta toplu girilmiş KDV bu satırlara oranla dağıtılır */
  legacy?: boolean;
  /** Elle girilen satır tutarı (belgenin KDV moduna göre); null = miktar × fiyat − indirim */
  tutarManual?: string | null;
};

/** KDV dahil modda girilen tutarı KDV hariçe çevirmek için bölen */
function kdvFactor(rate: number, includeTax: boolean): number {
  return includeTax && rate > 0 ? 1 + rate / 100 : 1;
}

function fmtInput(n: number): string {
  if (!Number.isFinite(n)) return "0";
  return String(Math.round((n + 1e-9) * 10000) / 10000);
}

const num = parseNum;

function nowTime(): string {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function newKey() {
  return Math.random().toString(36).slice(2, 10);
}

function variantLabel(v: ProductVariant): string {
  return [v.size, v.color, v.print_type, v.name].filter(Boolean).join(" / ") || v.name || `#${v.id}`;
}

type Props = {
  presetSupplier?: string;
  editId?: string | null;
};

/** Perakende Satış Gir düzeninde alış belgesi (yeni / düzenle) */
export default function PurchaseEntryForm({ presetSupplier = "", editId = null }: Props) {
  const router = useRouter();
  const [suppliers, setSuppliers] = useState<Supplier[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const supplierSearch = useSupplierSearch(suppliers, setSuppliers);
  const productSearch = useProductSearch(products, setProducts, { inStockOnly: false });
  const [supplierId, setSupplierId] = useState(presetSupplier);
  const [tarih, setTarih] = useState(() => localToday());
  const [saat, setSaat] = useState(nowTime());
  const [stokaGirdi, setStokaGirdi] = useState(true);
  const [aciklama, setAciklama] = useState("");
  const [faturaNo, setFaturaNo] = useState("");
  const [faturaTarihi, setFaturaTarihi] = useState("");
  const [lines, setLines] = useState<Line[]>([]);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [payRows, setPayRows] = useState<SplitPaymentRow[]>([]);
  const [existing, setExisting] = useState<PurchaseDetail | null>(null);
  const [discType, setDiscType] = useState<DiscountType>("amount");
  const [discValue, setDiscValue] = useState("0");
  /** Eski kayıt: başlık seviyesinde toplu KDV (satırlara dağıtılarak gösterilir). Oran girilince null. */
  const [legacyTax, setLegacyTax] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [bedelsiz, setBedelsiz] = useState(false);
  const [depoAdlari, setDepoAdlari] = useState<string[]>(["Ana Depo"]);
  useEffect(() => {
    apiFetch<{ name: string }[]>("/api/stock/warehouses?active=true")
      .then((w) => w.length && setDepoAdlari(w.map((x) => x.name)))
      .catch(() => undefined);
  }, []);
  const bedelsizPrices = useBedelsizPrices<Line>(lines, setLines, ["birim", "indirim"]);
  /** Girilen alış fiyatları / indirimler / elle tutarlar KDV dahil mi */
  const [kdvDahil, setKdvDahil] = useState(false);

  useEffect(() => {
    Promise.all([
      apiFetch<Supplier[]>("/api/suppliers?active=true&limit=1000"),
      apiFetch<Product[]>("/api/products?active_only=true&in_stock_only=false&limit=1000"),
    ])
      .then(([s, p]) => {
        setSuppliers(s);
        setProducts(p.filter((x) => x.product_type !== "hizmet"));
        if (!presetSupplier && !editId && s.length) setSupplierId((cur) => cur || String(s[0]!.id));
      })
      .catch((e) => setError(e instanceof Error ? e.message : "Yükleme hatası"));
  }, [presetSupplier, editId]);

  useEffect(() => {
    if (!editId) return;
    apiFetch<PurchaseDetail>(`/api/purchases/${editId}`)
      .then((p) => {
        setExisting(p);
        setBedelsiz(Boolean(p.is_free));
        const incl = Boolean(p.prices_include_tax);
        setKdvDahil(incl);
        setSupplierId(String(p.supplier_id));
        setTarih(String(p.purchase_date).slice(0, 10));
        setFaturaNo(p.invoice_no || "");
        setFaturaTarihi(p.invoice_date ? String(p.invoice_date).slice(0, 10) : "");
        const notes = p.notes || "";
        const m = notes.match(/Saat (\d{2}:\d{2})/);
        if (m) setSaat(m[1]!);
        setAciklama(notes.replace(/\s*·?\s*Saat \d{2}:\d{2}/, "").trim());
        setStokaGirdi(p.status === "confirmed");
        setDiscType(p.discount_type === "percent" ? "percent" : "amount");
        setDiscValue(String(Number(p.discount_value || 0)));
        const headerTax = r2(Number(p.tax_amount || 0));
        const hasLineTax = p.lines.some((l) => Number(l.tax_rate || 0) > 0 || Number(l.tax_amount || 0) > 0);
        const loaded: Line[] = p.lines.map((l) => ({
          key: newKey(),
          product_id: l.product_id ?? null,
          variant_id: l.variant_id ?? null,
          urun: l.product_name || l.description,
          secenek: l.variant_name || "",
          variants: [],
          depo: l.warehouse || "",
          miktar: String(Number(l.quantity)),
          birim:
            l.entered_unit_cost != null
              ? fmtInput(Number(l.entered_unit_cost))
              : fmtInput(Number(l.unit_cost) * kdvFactor(Number(l.tax_rate || 0), incl)),
          kdv: formatRate(Number(l.tax_rate || 0)),
          indirim:
            l.entered_discount != null
              ? fmtInput(Number(l.entered_discount))
              : fmtInput(Number(l.discount_amount || 0) * kdvFactor(Number(l.tax_rate || 0), incl)),
          not: l.line_note || "",
          legacy: true,
          tutarManual: l.manual_total != null ? String(Number(l.manual_total)) : null,
        }));
        const dType: DiscountType = p.discount_type === "percent" ? "percent" : "amount";
        const dVal = Number(p.discount_value || 0);
        const calcLines = (ls: Line[]) =>
          computeInvoice(
            ls.map((l) => {
              const f = kdvFactor(num(l.kdv), incl);
              const manual = l.tutarManual != null && l.tutarManual !== "";
              return {
                qty: num(l.miktar),
                price: num(l.birim) / f,
                discount: num(l.indirim) / f,
                rate: num(l.kdv),
                exactNet: manual ? num(l.tutarManual) / f : null,
              };
            }),
            dType,
            dVal,
          );
        let legacy: number | null = null;
        if (headerTax > 0) {
          if (hasLineTax) {
            // Satır oranları başlık KDV'sini veriyorsa oran modu; değilse (elle dağıtılmış) dağıtım modu
            if (Math.abs(calcLines(loaded).tax - headerTax) > 0.01) legacy = headerTax;
          } else {
            // Eski kayıt: KDV toplu girilmiş → standart orana denk geliyorsa satırlara oran yaz
            const base = calcLines(loaded).taxBase;
            const implied = base > 0 ? (headerTax / base) * 100 : 0;
            const std = [1, 8, 10, 18, 20].find((r) => Math.abs(r - implied) < 0.05);
            const withStd = std != null ? loaded.map((l) => ({ ...l, kdv: String(std) })) : null;
            if (withStd && Math.abs(calcLines(withStd).tax - headerTax) <= 0.001) {
              loaded.splice(0, loaded.length, ...withStd);
            } else {
              const rate = formatRate(r2(implied));
              loaded.forEach((l) => (l.kdv = rate));
              legacy = headerTax;
            }
          }
        }
        setLegacyTax(legacy);
        setLines(loaded);
      })
      .catch((e) => setError(e instanceof Error ? e.message : "Alış yüklenemedi"));
  }, [editId]);

  const legacyActive = legacyTax != null && lines.some((l) => l.legacy);
  /** Satırı fatura hesabına çevirir: girilen değerler KDV dahilse KDV hariçe indirgenir */
  const toCalcLine = (l: Line) => {
    const f = kdvFactor(num(l.kdv), kdvDahil);
    const manual = !bedelsiz && l.tutarManual != null && l.tutarManual !== "";
    return {
      qty: num(l.miktar),
      price: bedelsiz ? 0 : num(l.birim) / f,
      discount: bedelsiz ? 0 : num(l.indirim) / f,
      rate: num(l.kdv),
      exactNet: manual ? num(l.tutarManual) / f : null,
      inclTarget: manual && kdvDahil ? num(l.tutarManual) : null,
    };
  };
  const calc = useMemo(() => {
    const plain = computeInvoice(lines.map(toCalcLine), discType, num(discValue));
    if (!legacyActive) return plain;
    // Başlıktaki toplu KDV'yi eski satırlara (indirim sonrası matrah oranında) dağıt; yeni satırlar kendi oranıyla
    const idx = lines.map((l, i) => (l.legacy ? i : -1)).filter((i) => i >= 0);
    const shares = distribute(
      legacyTax!,
      idx.map((i) => Math.max(0, plain.lines[i]!.net - plain.lines[i]!.alloc)),
    );
    const manual = new Map(idx.map((i, k) => [i, shares[k]!]));
    return computeInvoice(
      lines.map((l, i) => ({
        ...toCalcLine(l),
        manualTax: manual.has(i) ? manual.get(i)! : null,
      })),
      discType,
      num(discValue),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lines, discType, discValue, legacyActive, legacyTax, kdvDahil, bedelsiz]);
  const toplam = calc.total;
  const odenen = useMemo(() => rowsSum(payRows), [payRows]);
  const kalan = Math.max(0, toplam - odenen);
  const isConfirmed = existing?.status === "confirmed";

  function updateLine(key: string, patch: Partial<Line>) {
    setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  }

  /** Elle tutar girildi → birim fiyat = (tutar + indirim) / miktar (aynı KDV modunda) */
  function setManualTotal(key: string, value: string) {
    setLines((prev) =>
      prev.map((l) => {
        if (l.key !== key) return l;
        if (value.trim() === "") return { ...l, tutarManual: null };
        const qty = num(l.miktar);
        const unit = qty > 0 ? (num(value) + Math.max(0, num(l.indirim))) / qty : num(l.birim);
        return { ...l, tutarManual: value, birim: fmtInput(unit) };
      }),
    );
  }

  /** Miktar / indirim değişince elle tutar korunur, birim fiyat yeniden hesaplanır */
  function updateQtyOrDiscount(key: string, patch: Partial<Line>) {
    setLines((prev) =>
      prev.map((l) => {
        if (l.key !== key) return l;
        const next = { ...l, ...patch };
        if (next.tutarManual != null && next.tutarManual !== "") {
          const qty = num(next.miktar);
          if (qty > 0) next.birim = fmtInput((num(next.tutarManual) + Math.max(0, num(next.indirim))) / qty);
        }
        return next;
      }),
    );
  }

  /** Satırın ekranda görünen tutarı (belgenin KDV modunda) */
  function displayTotal(l: Line, i: number): string {
    if (l.tutarManual != null && l.tutarManual !== "" && !bedelsiz) return l.tutarManual;
    const c = calc.lines[i];
    if (!c) return "0";
    if (!kdvDahil) return String(c.net);
    // KDV dahil: indirim sonrası net × (1 + oran) — genel indirim öncesi satır tutarı
    return String(r2(c.net * kdvFactor(num(l.kdv), true)));
  }

  /** KDV oranı değişince toplu (eski) KDV dağıtımı bırakılır; tüm satırlar oranla hesaplanır */
  function setRate(key: string, value: string) {
    setLegacyTax(null);
    updateLine(key, { kdv: value });
  }

  function setRateAll(value: string) {
    setLegacyTax(null);
    setLines((prev) => prev.map((l) => ({ ...l, kdv: value })));
  }

  async function addProduct(id: string) {
    if (!id) return;
    const listRow = products.find((p) => String(p.id) === id);
    let detail: ProductDetail | null = null;
    try {
      detail = await apiFetch<ProductDetail>(`/api/products/${id}`);
    } catch {
      detail = null;
    }
    const name = listRow?.name || detail?.name || "Ürün";
    const variants = detail?.variants || [];
    const v = variants.length === 1 ? variants[0]! : null;
    const cost = listRow?.purchase_price ?? listRow?.cost ?? detail?.purchase_price ?? detail?.cost ?? 0;
    const key = newKey();
    setLines((prev) => [
      ...prev,
      {
        // KDV oranı: son satırın oranı, yoksa %20

        key,
        product_id: Number(id),
        variant_id: v ? v.id : null,
        urun: name,
        secenek: v ? variantLabel(v) : "",
        variants,
        depo: detail?.warehouse || listRow?.warehouse || "Ana Depo",
        miktar: "1",
        birim: bedelsiz ? "0" : String(cost || ""),
        kdv: prev.length ? prev[prev.length - 1]!.kdv : DEFAULT_KDV,
        not: "",
        indirim: "0",
      },
    ]);
    setSelectedKey(key);
  }

  async function ensureVariants(l: Line) {
    if (!l.product_id || l.variants.length) return;
    try {
      const d = await apiFetch<ProductDetail>(`/api/products/${l.product_id}`);
      updateLine(l.key, { variants: d.variants || [] });
    } catch {
      /* ignore */
    }
  }

  function removeSelected() {
    if (!selectedKey) return;
    setLines((prev) => prev.filter((l) => l.key !== selectedKey));
    setSelectedKey(null);
  }

  async function save() {
    setError("");
    if (!supplierId) return setError("Tedarikçi seçin.");
    if (!lines.length) return setError("Alışa en az bir ürün ekleyin.");
    for (const l of lines) {
      if (!(num(l.miktar) > 0)) return setError(`${l.urun}: miktar sıfırdan büyük olmalı.`);
      if (l.variants.length > 1 && !l.variant_id) return setError(`${l.urun}: seçenek (varyant) seçin.`);
    }
    if (num(discValue) < 0) return setError("Genel indirim negatif olamaz.");
    if (discType === "percent" && num(discValue) > 100) return setError("Genel indirim yüzdesi 100'ü geçemez.");
    if (!bedelsiz && odenen > toplam + 0.01) return setError("Ödenen tutar alış toplamından büyük olamaz.");
    const payments = bedelsiz ? [] : rowsToPayload(payRows);
    for (const l of lines) {
      const r = num(l.kdv);
      if (r < 0 || r > 100) return setError(`${l.urun}: KDV oranı 0–100 arasında olmalı.`);
    }
    const payloadLines = lines.map((l, i) => {
      const qty = num(l.miktar);
      return {
        description: [l.urun, l.secenek].filter(Boolean).join(" — ").slice(0, 255),
        quantity: qty,
        // Girilen değerler belgenin KDV modunda gönderilir; API KDV dahilse hariçe çevirir
        unit_cost: bedelsiz ? 0 : num(l.birim),
        discount_amount: bedelsiz ? 0 : Math.max(0, num(l.indirim)),
        manual_total:
          bedelsiz || l.tutarManual == null || l.tutarManual === "" ? null : Math.max(0, num(l.tutarManual)),
        tax_rate: bedelsiz ? 0 : r2(num(l.kdv)),
        // Eski toplu KDV dağıtımı: satır tutarı elle gönderilir (genel toplam değişmesin)
        tax_amount: bedelsiz ? null : legacyActive && l.legacy ? calc.lines[i]!.tax : null,
        product_id: l.product_id,
        variant_id: l.variant_id,
        line_note: l.not.trim() || null,
        // Stok girilecek depo (boşsa sunucu ürünün ana deposunu / Ana Depo'yu kullanır)
        warehouse: l.depo.trim() || null,
      };
    });
    const tax = calc.tax;
    const discountPayload = { discount_type: discType, discount_value: Math.max(0, num(discValue)) };
    const notes = [aciklama.trim(), `Saat ${saat}`].filter(Boolean).join(" · ");
    setBusy(true);
    try {
      let purchase: PurchaseDetail;
      if (existing) {
        const body: Record<string, unknown> = {
          purchase_date: tarih,
          invoice_no: faturaNo.trim() || null,
          invoice_date: faturaTarihi || null,
          is_free: bedelsiz,
          prices_include_tax: kdvDahil,
          notes,
          tax_amount: tax,
          ...discountPayload,
          lines: payloadLines,
        };
        if (existing.status === "draft") body.supplier_id = Number(supplierId);
        purchase = await apiFetch<PurchaseDetail>(`/api/purchases/${existing.id}`, {
          method: "PUT",
          body: JSON.stringify(body),
        });
        if (existing.status === "draft" && stokaGirdi) {
          await apiFetch(`/api/purchases/${existing.id}/confirm`, { method: "POST" });
        }
      } else {
        purchase = await apiFetch<PurchaseDetail>("/api/purchases", {
          method: "POST",
          body: JSON.stringify({
            supplier_id: Number(supplierId),
            purchase_date: tarih,
            invoice_no: faturaNo.trim() || null,
            invoice_date: faturaTarihi || null,
          is_free: bedelsiz,
            prices_include_tax: kdvDahil,
            notes,
            tax_amount: tax,
            ...discountPayload,
            confirm: stokaGirdi,
            lines: payloadLines,
          }),
        });
      }
      if (payments.length && odenen > 0) {
        try {
          await apiFetch(`/api/suppliers/${purchase.supplier_id}/movements`, {
            method: "POST",
            body: JSON.stringify({
              movement_type: "payment",
              amount: Math.round(rowsSum(payRows) * 100) / 100,
              movement_date: tarih,
              purchase_id: purchase.id,
              note: `Alış ödemesi — ${purchase.purchase_number}`,
              post_to_finance: true,
              payments,
            }),
          });
        } catch (e) {
          setError(
            `Alış kaydedildi (${purchase.purchase_number}) ancak ödeme işlenemedi: ${
              e instanceof Error ? e.message : "hata"
            }. Ödemeyi tedarikçi kartından girin.`,
          );
          return;
        }
      }
      router.push(`/purchases/${purchase.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Kayıt hatası");
    } finally {
      setBusy(false);
    }
  }

  const numCls = "bk-input py-0.5 tabular-nums text-right";
  /** Tıklayınca / odaklanınca mevcut değer seçilir; üstüne yazınca eski değer (örn. 0) kalmaz */
  const selectOnFocus = {
    onFocus: (e: React.FocusEvent<HTMLInputElement>) => e.currentTarget.select(),
    onMouseUp: (e: React.MouseEvent<HTMLInputElement>) => {
      const el = e.currentTarget;
      if (el.dataset.bkSel === "1") return;
      e.preventDefault();
      el.select();
      el.dataset.bkSel = "1";
    },
    onBlur: (e: React.FocusEvent<HTMLInputElement>) => {
      delete e.currentTarget.dataset.bkSel;
    },
  };

  return (
    <div className="space-y-2">
      {error && <div className="rounded bg-red-50 text-red-700 px-3 py-2 text-sm">{error}</div>}
      <div className="bk-entry-grid">
        {/* SOL — ALIŞ */}
        <fieldset className="rounded border border-baykus-line bg-white px-3 py-2.5 space-y-2.5 min-w-0">
          <legend className="px-1 text-xs font-bold tracking-wide">{existing ? `ALIŞ · ${existing.purchase_number}` : "ALIŞ"}</legend>

          <div className="flex flex-wrap items-center gap-2 pb-1">
            <button
              type="button"
              data-baykus-save
              disabled={busy}
              onClick={() => void save()}
              className="bk-btn bk-btn-desktop-red text-sm font-bold px-4 py-2"
            >
              {busy ? "Kaydediliyor…" : existing ? "✓ Alışı Güncelle" : "+ Alış Kaydet"}
            </button>
            <Link
              href={existing ? `/purchases/${existing.id}` : "/purchases"}
              className="bk-btn bk-btn-desktop-orange text-sm font-bold px-4 py-2"
            >
              − Geri Dön
            </Link>
          </div>

          <div className="bk-entry-row">
            <label className="text-xs font-medium">Tedarikçi *</label>
            {existing && existing.status !== "draft" ? (
              <div className="text-sm font-semibold truncate">{existing.supplier_name}</div>
            ) : (
              <LiveSearchSelect
                required
                value={supplierId}
                onChange={(id) => setSupplierId(id)}
                options={supplierSearch.options}
                fetchMatches={supplierSearch.fetchMatches}
                placeholder="Tedarikçi ara…"
              />
            )}
          </div>

          <div className="bk-entry-row">
            <label className="text-xs font-medium">Tarih</label>
            <div className="bk-date-time">
              <input type="date" className="bk-input" value={tarih} onChange={(e) => setTarih(e.target.value)} />
              <input type="time" className="bk-input" value={saat} onChange={(e) => setSaat(e.target.value)} />
            </div>
          </div>

          <div className="bk-entry-row">
            <label className="text-xs font-medium" htmlFor="pe-fatura-no">Fatura No</label>
            <input
              id="pe-fatura-no"
              className="bk-input"
              value={faturaNo}
              maxLength={50}
              placeholder="Tedarikçi fatura no (örn. ABC2026000000123)"
              onChange={(e) => setFaturaNo(e.target.value)}
            />
          </div>

          <div className="bk-entry-row">
            <label className="text-xs font-medium" htmlFor="pe-fatura-tarihi">Fatura Tarihi</label>
            <input
              id="pe-fatura-tarihi"
              type="date"
              className="bk-input"
              value={faturaTarihi}
              onChange={(e) => setFaturaTarihi(e.target.value)}
              title="Boş bırakılırsa alış tarihi kullanılır"
            />
          </div>

          <div className="bk-entry-row">
            <label className="text-xs font-medium">Genel Toplam</label>
            <div className="text-base font-bold tabular-nums">
              {formatMoney(toplam)}
              <span className="ml-1 text-[10px] font-normal text-baykus-muted">KDV dahil</span>
            </div>
          </div>

          <BedelsizToggle
            kind="alis"
            checked={bedelsiz}
            onChange={(v) => {
              bedelsizPrices.apply(v);
              setBedelsiz(v);
              if (v) {
                setPayRows([]);
                setLegacyTax(null);
                setLines((prev) => prev.map((l) => ({ ...l, tutarManual: null })));
              }
            }}
          />

          {!bedelsiz && (
          <div>
            <div className="text-xs font-medium mb-1.5">
              Kasa / Banka / Hesap · Ödeme{" "}
              <span className="font-normal text-baykus-muted">(boş bırakırsanız tamamı cari borç)</span>
            </div>
            <SplitPaymentRows expectedTotal={toplam} mode="odeme" autoFill={false} allowPartial onChange={setPayRows} />
          </div>
          )}

          <div className="bk-entry-row">
            <label className="text-xs font-medium">Cari Borç</label>
            <div className={`text-sm font-bold tabular-nums ${kalan > 0 ? "text-red-700" : "text-emerald-700"}`}>
              {formatMoney(kalan)}
              <span className="ml-1 text-[10px] font-normal text-baykus-muted">tedarikçi cari borcuna yazılır</span>
            </div>
          </div>

          <label className="inline-flex items-start gap-2 text-xs font-medium">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={stokaGirdi}
              disabled={isConfirmed}
              onChange={(e) => setStokaGirdi(e.target.checked)}
            />
            <span>
              Ürünler stoka girdi
              <span className="block text-[10px] text-baykus-muted font-normal">
                {isConfirmed
                  ? "Onaylı alış — kalem değişikliği stok ve cariye yansır"
                  : "İşaretli değilse taslak olarak kaydedilir (stok ve cari işlenmez)"}
              </span>
            </span>
          </label>

          <div>
            <label className="block text-xs font-medium mb-1">Açıklama</label>
            <textarea
              className="bk-input min-h-[90px]"
              value={aciklama}
              onChange={(e) => setAciklama(e.target.value)}
              placeholder="İrsaliye / fatura no, not…"
            />
          </div>
        </fieldset>

        {/* SAĞ — ÜRÜNLER */}
        <fieldset className="rounded border border-baykus-line bg-white px-3 py-2.5 space-y-2 min-w-0">
          <legend className="px-1 text-xs font-bold tracking-wide">ÜRÜNLER</legend>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium">Girilen fiyatlar:</span>
            <div className="inline-flex rounded border border-baykus-line overflow-hidden" role="group" aria-label="KDV dahil / hariç">
              {([
                [false, "KDV Hariç"],
                [true, "KDV Dahil"],
              ] as [boolean, string][]).map(([v, label]) => (
                <button
                  key={label}
                  type="button"
                  disabled={bedelsiz}
                  onClick={() => setKdvDahil(v)}
                  className={`px-3 py-1 text-xs font-bold disabled:opacity-50 ${
                    kdvDahil === v ? "bg-baykus-primary text-white" : "bg-white text-baykus-text"
                  }`}
                  title={
                    v
                      ? "Alış fiyatı, indirim ve elle girilen tutar KDV dahildir"
                      : "Alış fiyatı, indirim ve elle girilen tutar KDV hariçtir"
                  }
                >
                  {label}
                </button>
              ))}
            </div>
            <span className="text-[10px] text-baykus-muted">
              {kdvDahil
                ? "Fiyatlar KDV dahil giriliyor — KDV içinden ayrıştırılır"
                : "Fiyatlar KDV hariç giriliyor — KDV üzerine eklenir"}
            </span>
          </div>
          <LiveSearchSelect
            value=""
            clearOnSelect
            options={productSearch.options}
            fetchMatches={productSearch.fetchMatches}
            placeholder="Ürün ara… isim, SKU veya barkod (stoksuz ürünler dahil)"
            emptyText="Ürün bulunamadı"
            onChange={(id) => void addProduct(id)}
          />

          <div className="bk-table-wrap bk-entry-table-wrap">
            <table className="bk-table bk-entry-table bk-alis-table">
              <thead>
                <tr>
                  <th>Ürün</th>
                  <th>Seçenek</th>
                  <th>Depo</th>
                  <th className="text-right">Miktar</th>
                  <th className="text-right" title={kdvDahil ? "KDV dahil birim fiyat" : "KDV hariç birim fiyat"}>Alış Fiyatı{kdvDahil && <span className="block text-[9px] font-normal opacity-80">KDV dahil</span>}</th>
                  <th className="text-right">İndirim ₺</th>
                  <th className="text-right" title={kdvDahil ? "Miktar × Alış Fiyatı − İndirim (KDV dahil) — elle yazılabilir" : "Miktar × Alış Fiyatı − İndirim (KDV hariç) — elle yazılabilir"}>
                    Tutar{kdvDahil && <span className="block text-[9px] font-normal opacity-80">KDV dahil</span>}
                  </th>
                  <th className="text-right">KDV %</th>
                  <th className="text-right">KDV Tutarı</th>
                  <th>Açıklama</th>
                </tr>
              </thead>
              <tbody>
                {lines.map((l, i) => (
                  <tr
                    key={l.key}
                    onClick={() => setSelectedKey(l.key)}
                    className={selectedKey === l.key ? "bg-sky-50" : ""}
                  >
                    <td className="font-medium min-w-[5.5rem]">{l.urun}</td>
                    <td className="min-w-[5rem]">
                      {l.product_id && (l.variants.length > 0 || l.variant_id) ? (
                        <select
                          className="bk-input py-0.5"
                          value={l.variant_id ?? ""}
                          onFocus={() => void ensureVariants(l)}
                          onChange={(e) => {
                            const v = l.variants.find((x) => String(x.id) === e.target.value);
                            updateLine(l.key, {
                              variant_id: v ? v.id : null,
                              secenek: v ? variantLabel(v) : "",
                            });
                          }}
                        >
                          <option value="">Seçin</option>
                          {!l.variants.length && l.variant_id && (
                            <option value={l.variant_id}>{l.secenek || `#${l.variant_id}`}</option>
                          )}
                          {l.variants.map((v) => (
                            <option key={v.id} value={v.id}>
                              {variantLabel(v)} (stok: {v.stock_qty ?? 0})
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          className="bk-input py-0.5"
                          value={l.secenek}
                          onChange={(e) => updateLine(l.key, { secenek: e.target.value })}
                        />
                      )}
                    </td>
                    <td>
                      <select
                        className="bk-input py-0.5 w-24"
                        value={l.depo}
                        title="Alınan stok bu depoya girer"
                        onChange={(e) => updateLine(l.key, { depo: e.target.value })}
                      >
                        <option value="">Ürün deposu</option>
                        {[...new Set([...depoAdlari, l.depo].filter(Boolean))].map((d) => (
                          <option key={d} value={d}>
                            {d}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <input {...selectOnFocus} inputMode="decimal" className={`${numCls} w-16`} value={l.miktar} onChange={(e) => updateQtyOrDiscount(l.key, { miktar: e.target.value })} />
                    </td>
                    <td>
                      <input inputMode="decimal" className={`${numCls} w-20 disabled:bg-slate-100`} value={l.birim} placeholder="0,00" disabled={bedelsiz} {...selectOnFocus} title={bedelsiz ? "Bedelsiz alış — fiyat 0" : kdvDahil ? "KDV dahil birim fiyat" : "KDV hariç birim fiyat"} onChange={(e) => updateLine(l.key, { birim: e.target.value, tutarManual: null })} />
                    </td>
                    <td>
                      <input {...selectOnFocus} inputMode="decimal" className={`${numCls} w-16`} value={l.indirim} disabled={bedelsiz} onChange={(e) => updateQtyOrDiscount(l.key, { indirim: e.target.value })} />
                    </td>
                    <td className="text-right">
                      <input
                        inputMode="decimal"
                        className={`${numCls} w-[5.5rem] font-semibold ${l.tutarManual != null && l.tutarManual !== "" && !bedelsiz ? "border-amber-400 bg-amber-50" : ""}`}
                        value={displayTotal(l, i)}
                        disabled={bedelsiz}
                        title={
                          bedelsiz
                            ? "Bedelsiz alış — tutar 0"
                            : "Tutarı elle yazabilirsiniz; birim fiyat tutar / miktar olarak hesaplanır. Birim fiyatı değiştirirseniz tutar yeniden hesaplanır."
                        }
                        onChange={(e) => setManualTotal(l.key, e.target.value)}
                        {...selectOnFocus}
                      />
                    </td>
                    <td>
                      <input
                        inputMode="decimal"
                        list="bk-kdv-rates"
                        className={`${numCls} w-16`}
                        value={l.kdv}
                        title="KDV oranı (%)"
                        onChange={(e) => setRate(l.key, e.target.value)}
                      />
                    </td>
                    <td className="tabular-nums whitespace-nowrap text-right text-baykus-muted">
                      {formatMoney(calc.lines[i]?.tax ?? 0)}
                    </td>
                    <td className="min-w-[7rem]">
                      <input
                        className="bk-input py-0.5 w-full"
                        value={l.not}
                        placeholder="Örn. 45x60 ön baskı"
                        maxLength={2000}
                        onChange={(e) => updateLine(l.key, { not: e.target.value })}
                      />
                    </td>
                  </tr>
                ))}
                {lines.length === 0 && (
                  <tr>
                    <td colSpan={10} className="text-center text-baykus-muted py-8">
                      Alışa ürün eklemek için yukarıdan arayın
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <datalist id="bk-kdv-rates">
            {KDV_RATES.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-baykus-muted">{lines.length} kalem</span>
            <button type="button" onClick={removeSelected} disabled={!selectedKey} className="bk-btn bk-btn-desktop-red text-xs font-bold disabled:opacity-50">
              Seçili Satırı Sil
            </button>
          </div>

          {legacyActive && (
            <div className="rounded bg-amber-50 border border-amber-200 px-3 py-1.5 text-[11px] text-amber-900">
              Bu alışta KDV toplu girilmiş ({formatMoney(legacyTax!)}); satırlara tutarları oranında dağıtılarak
              gösteriliyor. Bir satırın KDV oranını değiştirirseniz tüm satırlar kendi oranıyla hesaplanır.
            </div>
          )}

          {/* Fatura altı toplamlar */}
          <InvoiceTotalsFooter
            calc={calc}
            discType={discType}
            discValue={discValue}
            onDiscType={setDiscType}
            onDiscValue={setDiscValue}
            onRateAll={setRateAll}
            lineCount={lines.length}
            paid={odenen}
          />
        </fieldset>
      </div>
    </div>
  );
}
