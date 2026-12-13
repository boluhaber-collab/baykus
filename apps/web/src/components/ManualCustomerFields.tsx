"use client";

export type ManualCustomer = { name: string; phone: string; email: string; address: string };
export const EMPTY_MANUAL: ManualCustomer = { name: "", phone: "", email: "", address: "" };

/** Cari hesabı olmayan kişi için serbest müşteri alanları (müşteri kaydı oluşturulmaz). */
export default function ManualCustomerFields({
  value,
  onChange,
  inputClassName,
}: {
  value: ManualCustomer;
  onChange: (v: ManualCustomer) => void;
  inputClassName: string;
}) {
  const set = (patch: Partial<ManualCustomer>) => onChange({ ...value, ...patch });
  return (
    <div className="mt-2 rounded-lg border border-amber-200 bg-amber-50/60 p-3 space-y-2">
      <div className="text-[11px] text-amber-800">
        Manuel müşteri: cari kart açılmaz, bilgiler yalnızca bu teklifte saklanır.
      </div>
      <div className="grid sm:grid-cols-2 gap-2">
        <div>
          <label className="block text-[10px] text-baykus-muted mb-0.5">Ad / Firma</label>
          <input className={inputClassName} value={value.name} onChange={(e) => set({ name: e.target.value })} />
        </div>
        <div>
          <label className="block text-[10px] text-baykus-muted mb-0.5">Telefon (WhatsApp)</label>
          <input
            className={inputClassName}
            inputMode="tel"
            value={value.phone}
            onChange={(e) => set({ phone: e.target.value })}
            placeholder="0532 123 45 67"
          />
        </div>
        <div>
          <label className="block text-[10px] text-baykus-muted mb-0.5">E-posta</label>
          <input
            className={inputClassName}
            type="email"
            value={value.email}
            onChange={(e) => set({ email: e.target.value })}
          />
        </div>
        <div>
          <label className="block text-[10px] text-baykus-muted mb-0.5">Adres</label>
          <input className={inputClassName} value={value.address} onChange={(e) => set({ address: e.target.value })} />
        </div>
      </div>
    </div>
  );
}
