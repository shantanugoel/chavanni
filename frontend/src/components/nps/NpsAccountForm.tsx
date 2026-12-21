import React, { useState } from "react";
import { apiJson } from "../../lib/api";
import { panOptionLabel } from "../../lib/pan";
import {  labelCls, type NpsPan } from "./npsShared";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";
import { PlusIcon } from "../ui/icons";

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
        <Select required value={pan} onChange={(e) => setPan(e.target.value)} fieldSize="sm" className="mt-1 w-full">
          <option value="">Select PAN…</option>
          {pans.map((p) => (
            <option key={p.pan_id} value={p.pan}>
              {panOptionLabel(p)}
            </option>
          ))}
        </Select>
      </label>
      <label className="block">
        <span className={labelCls}>PRAN (12 characters)</span>
        <Input
          required
          value={pran}
          onChange={(e) => setPran(e.target.value.toUpperCase())}
          placeholder="12-digit PRAN"
          autoComplete="off"
          fieldSize="sm"
          mono className="mt-1 w-full"
        />
      </label>
      <label className="block">
        <span className={labelCls}>Tier</span>
        <Select value={tier} onChange={(e) => setTier(e.target.value)} fieldSize="sm" className="mt-1 w-full">
          <option value="I">Tier I (locked)</option>
          <option value="II">Tier II</option>
        </Select>
      </label>
      <Button
        type="submit"
        disabled={busy}
        variant="primary"
        size="sm"
      >
        <PlusIcon className="w-3.5 h-3.5" /> Save NPS account
      </Button>
    </form>
  );
};
