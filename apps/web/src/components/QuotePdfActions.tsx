"use client";

import { useState } from "react";
import { fetchPdfBlob, formatMoney } from "@/lib/api";
import { formatTrDate } from "@/lib/dates";
import { isPlausibleWaPhone, normalizeWaPhone } from "@/lib/phone";

type Props = {
  quoteId: number;
  quoteNumber: string;
  total: number;
  validUntil?: string | null;
  /** Müşteri kartı ya da elle girilen telefon */
  defaultPhone?: string | null;
  companyName?: string | null;
  className?: string;
};

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** Teklif detayı: PDF Kaydet · Yazdır · WhatsApp ile Gönder (telefon girilebilir). */
export default function QuotePdfActions({
  quoteId,
  quoteNumber,
  total,
  validUntil,
  defaultPhone,
  companyName,
  className,
}: Props) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [showWa, setShowWa] = useState(false);
  const [phone, setPhone] = useState(defaultPhone || "");
  const filename = quoteNumber + ".pdf";

  async function savePdf() {
    setBusy("pdf");
    setError("");
    try {
      saveBlob(await fetchPdfBlob("/api/quotes/" + quoteId + "/pdf"), filename);
    } catch (e) {
      setError(e instanceof Error ? e.message : "PDF hatası");
    } finally {
      setBusy("");
    }
  }

  async function printPdf() {
    setBusy("print");
    setError("");
    try {
      const blob = await fetchPdfBlob("/api/quotes/" + quoteId + "/pdf?inline=1");
      const url = URL.createObjectURL(blob);
      const frame = document.createElement("iframe");
      frame.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0;";
      frame.src = url;
      frame.onload = () => {
        try {
          frame.contentWindow?.focus();
          frame.contentWindow?.print();
        } catch {
          window.open(url, "_blank");
        }
        setTimeout(() => {
          frame.remove();
          URL.revokeObjectURL(url);
        }, 60_000);
      };
      document.body.appendChild(frame);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Yazdırma hatası");
    } finally {
      setBusy("");
    }
  }

  async function sendWhatsApp() {
    setError("");
    setInfo("");
    const number = normalizeWaPhone(phone);
    if (!isPlausibleWaPhone(number)) {
      setError("Geçerli bir WhatsApp numarası girin (ör. 0532 123 45 67).");
      return;
    }
    setBusy("wa");
    try {
      const blob = await fetchPdfBlob("/api/quotes/" + quoteId + "/pdf");
      const text =
        "Merhaba, " +
        quoteNumber +
        " numaralı teklifimiz ektedir. Toplam: " +
        formatMoney(total) +
        (validUntil ? " · Geçerlilik: " + formatTrDate(validUntil) : "") +
        (companyName ? "\n" + companyName : "");
      const file = new File([blob], filename, { type: "application/pdf" });
      const nav = navigator as Navigator & { canShare?: (d: ShareData) => boolean };
      if (nav.canShare && nav.canShare({ files: [file] }) && typeof nav.share === "function") {
        try {
          await nav.share({ files: [file], title: quoteNumber, text });
          setInfo("Paylaşım penceresinden WhatsApp'ı seçip " + number + " numaralı kişiyi seçin.");
          return;
        } catch (e) {
          if (e instanceof DOMException && e.name === "AbortError") return;
          // paylaşım başarısız → aşağıdaki yönteme düş
        }
      }
      saveBlob(blob, filename);
      const url = "https://wa.me/" + number + "?text=" + encodeURIComponent(text);
      const w = window.open(url, "_blank", "noopener");
      setInfo(
        w
          ? "PDF indirildi ve WhatsApp açıldı — indirilen PDF'i sohbete ekleyip gönderin."
          : "PDF indirildi. WhatsApp açılmadıysa: " + url,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "WhatsApp hatası");
    } finally {
      setBusy("");
    }
  }

  const btn = "rounded-lg border px-4 py-2 text-sm disabled:opacity-50";
  return (
    <div className={className}>
      <div className="flex flex-wrap gap-2 items-center">
        <button type="button" disabled={!!busy} onClick={() => void savePdf()} className={btn}>
          {busy === "pdf" ? "Hazırlanıyor…" : "PDF Kaydet"}
        </button>
        <button type="button" disabled={!!busy} onClick={() => void printPdf()} className={btn}>
          {busy === "print" ? "Hazırlanıyor…" : "Yazdır"}
        </button>
        <button
          type="button"
          disabled={!!busy}
          onClick={() => setShowWa((v) => !v)}
          className={btn + " border-emerald-300 text-emerald-700"}
        >
          WhatsApp ile Gönder
        </button>
      </div>
      {showWa && (
        <div className="mt-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-3 text-sm space-y-2 max-w-xl">
          <div className="flex flex-wrap gap-2 items-center">
            <input
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="WhatsApp no (0532 123 45 67)"
              inputMode="tel"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm w-60"
            />
            <button
              type="button"
              disabled={!!busy}
              onClick={() => void sendWhatsApp()}
              className="rounded-lg bg-emerald-600 text-white px-4 py-2 text-sm disabled:opacity-50"
            >
              {busy === "wa" ? "Hazırlanıyor…" : "Gönder"}
            </button>
            {phone.trim() && (
              <span className="text-xs text-slate-500">→ {normalizeWaPhone(phone) || "—"}</span>
            )}
          </div>
          <p className="text-[11px] text-slate-600">
            WhatsApp bağlantıyla dosya ekleyemez: tarayıcı destekliyorsa PDF doğrudan paylaşılır; desteklemiyorsa PDF
            indirilir ve numaranın WhatsApp sohbeti mesaj hazır şekilde açılır — indirilen PDF'i sohbete siz eklersiniz.
          </p>
        </div>
      )}
      {error && <div className="mt-2 rounded bg-red-50 text-red-700 px-3 py-1.5 text-xs">{error}</div>}
      {info && <div className="mt-2 rounded bg-emerald-50 text-emerald-800 px-3 py-1.5 text-xs">{info}</div>}
    </div>
  );
}
