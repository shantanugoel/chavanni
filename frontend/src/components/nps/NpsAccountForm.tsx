import { Plus } from "lucide-react";
import React, { useState } from "react";
import { apiJson } from "../../lib/api";
import { panOptionLabel } from "../../lib/pan";
import { field, labelCls, type NpsPan } from "./npsShared";

export interface NpsAccountFormProps {
  pans: NpsPan[];
  initialPan: string;
  onSaved: (message: string) => Promise<void>;
  onError: (message: string) => void;
}

export const NpsAccountForm: React.FC<NpsAccountFormProps> = ({
  pans,
  initialPan,
  onSaved,
  onError,
}) => {
  const [pan, setPan] = useState(initialPan);
  const [pran, setPran] = useState("");
  const [tier, setTier] = useState("I");
  const [busy, setBusy] = useState(false);
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
          await apiJson("/api/nps/accounts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pan, pran, tier }),
          });
          setPran("");
          await onSaved("NPS account saved. A PRAN has one account per tier.");
        } catch (err) {
          onError(err instanceof Error ? err.message : "Could not add NPS account");
        } finally {
          setBusy(false);
        }
      }}
      className="grid grid-cols-1 sm:grid-cols-4 gap-2 items-end"
    >
      <label className="block">
        <span className={labelCls}>Owner PAN</span>
        <select required value={pan} onChange={(e) => setPan(e.target.value)} className={field}>
          <option value="">Select PAN…</option>
          {pans.map((p) => (
            <option key={p.pan_id} value={p.pan}>
              {panOptionLabel(p)}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        <span className={labelCls}>PRAN (12 characters)</span>
        <input
          required
          value={pran}
          onChange={(e) => setPran(e.target.value.toUpperCase())}
          placeholder="12-digit PRAN"
          autoComplete="off"
          className={`${field} font-mono-code`}
        />
      </label>
      <label className="block">
        <span className={labelCls}>Tier</span>
        <select value={tier} onChange={(e) => setTier(e.target.value)} className={field}>
          <option value="I">Tier I (locked)</option>
          <option value="II">Tier II</option>
        </select>
      </label>
      <button
        type="submit"
        disabled={busy}
        className="px-3 py-2 rounded-[6px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12.5px] font-semibold disabled:opacity-50 inline-flex items-center justify-center gap-1.5"
      >
        <Plus className="w-3.5 h-3.5" /> Save NPS account
      </button>
    </form>
  );
};
