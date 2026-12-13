"use client";

import { useState } from "react";

export type ConvertMode = "customer" | "retail";

/** Satışa Dönüştür onayı. Elle müşterili tekliflerde müşteri kartı oluştur / perakende seçimi sorulur. */
export default function ConvertQuoteModal({
  quoteNumber,
  manualName,
  isManual,
  busy,
  onCancel,
  onConfirm,
}: {
  quoteNumber: string;
  manualName?: string | null;
  isManual: boolean;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: (mode: ConvertMode | undefined) => void;
}) {
  const [mode, setMode] = useState<ConvertMode>("customer");
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onCancel}>
      <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl space-y-3" onClick={(e) => e.stopPropagation()}>
        <h3 className="font-semibold">Teklif {quoteNumber} satışa dönüştürülsün mü?</h3>
        <p className="text-sm text-slate-600">
          Teklifteki ürünler ve tutarlar (KDV dahil) yeni bir satış/siparişe aktarılır; teklif “Siparişe Dönüştü”
          olarak işaretlenir ve satışa bağlanır.
        </p>
        {isManual && (
          <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50/60 p-3 text-sm">
            <div className="text-xs text-amber-800">
              {manualName || "Bu kişi"} için cari hesap yok. Nasıl devam edilsin?
            </div>
            <label className="flex items-start gap-2">
              <input type="radio" checked={mode === "customer"} onChange={() => setMode("customer")} />
              <span>
                <strong>Müşteri kartı oluştur</strong> — elle girilen ad, telefon, e-posta ve adresle yeni cari müşteri
                açılır (aynı telefonlu kart varsa o kullanılır).
              </span>
            </label>
            <label className="flex items-start gap-2">
              <input type="radio" checked={mode === "retail"} onChange={() => setMode("retail")} />
              <span>
                <strong>Perakende satış</strong> — müşterisiz kaydedilir, bilgiler sipariş notuna yazılır.
              </span>
            </label>
          </div>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" onClick={onCancel} className="rounded-lg border px-4 py-2 text-sm">
            Vazgeç
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => onConfirm(isManual ? mode : undefined)}
            className="rounded-lg bg-emerald-600 text-white px-4 py-2 text-sm disabled:opacity-50"
          >
            {busy ? "Dönüştürülüyor…" : "Satışa Dönüştür"}
          </button>
        </div>
      </div>
    </div>
  );
}
