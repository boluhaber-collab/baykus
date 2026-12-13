import type { ExpandDetailPayload } from "@/components/ExpandableMovementTable";
import { formatMoney } from "@/lib/api";
import { formatTrDate } from "@/lib/dates";

export type PaymentDetail = {
  movement_id: number;
  movement_type: string;
  date: string | null;
  amount: number;
  method: string;
  method_source: string;
  accounts: {
    kind: "kasa" | "banka";
    name: string;
    institution?: string | null;
    account_type?: string | null;
    method: string;
    amount: number;
  }[];
  description: string | null;
  document_id: number | null;
  document_no: string | null;
  bh_import: boolean;
  bh_belge?: string | null;
  bh_user?: string | null;
};

/** Ödeme/tahsilat satırı açılır penceresi: ürün kalemleri yerine ödeme şekli + hesap bilgisi. */
export function paymentDetailPayload(
  d: PaymentDetail,
  docLabel: "Alış No" | "Satış No",
): ExpandDetailPayload {
  const facts: { label: string; value: string }[] = [];
  facts.push({ label: "Ödeme şekli", value: d.method });
  if (d.accounts.length > 0) {
    facts.push({
      label: d.accounts.length > 1 ? "Hesaplar" : "Hesap",
      value: d.accounts
        .map((a) => {
          const kind = a.kind === "kasa" ? "Kasa" : a.account_type && a.account_type !== "Banka" ? a.account_type : "Banka";
          const inst = a.institution && a.institution !== a.name ? " (" + a.institution + ")" : "";
          const part = d.accounts.length > 1 ? " · " + formatMoney(a.amount) : "";
          return kind + ": " + a.name + inst + part;
        })
        .join(" | "),
    });
  } else {
    facts.push({ label: "Hesap", value: "Kasa/banka hesabı bağlı değil" });
  }
  facts.push({ label: "Tarih", value: d.date ? formatTrDate(d.date) : "—" });
  facts.push({ label: "Tutar", value: formatMoney(d.amount) });
  if (d.document_no) facts.push({ label: docLabel, value: d.document_no });
  else if (d.bh_belge) facts.push({ label: "Belge", value: d.bh_belge });
  return { facts, note: d.description || "", userName: d.bh_user || null };
}
