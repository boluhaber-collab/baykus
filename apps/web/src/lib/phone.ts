/** Telefonu WhatsApp (wa.me) biçimine çevirir: yalnızca rakam, Türkiye için 90XXXXXXXXXX. */
export function normalizeWaPhone(raw: string | null | undefined): string {
  let d = String(raw ?? "").replace(/\D+/g, "");
  if (!d) return "";
  if (d.startsWith("00")) d = d.slice(2);
  if (d.startsWith("90") && d.length === 12) return d;
  if (d.startsWith("0") && d.length === 11) return "90" + d.slice(1);
  if (d.length === 10 && d.startsWith("5")) return "90" + d;
  if (d.length === 10) return "90" + d;
  return d;
}

/** 90XXXXXXXXXX geçerli bir Türkiye cep/sabit numarası mı (12 hane)? Yurt dışı numaralar için 11-15 hane kabul edilir. */
export function isPlausibleWaPhone(n: string): boolean {
  return /^\d{11,15}$/.test(n);
}
