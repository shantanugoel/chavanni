// Pure helpers for the corporate action form (issues #25 and #26). No React here so they can be tested alone.

export type CorporateActionKind = "BONUS" | "SPLIT" | "DEMERGER" | "MERGER" | "ISIN_CHANGE";

export interface CorporateActionFormValues {
  kind: CorporateActionKind;
  exDate: string;
  recordDate: string;
  allotmentDate: string;
  /** Bonus: shares held. Split: old shares. Merger/demerger: old shares. */
  held: string;
  /** Bonus: new shares received. Split: new shares. Merger/demerger: new shares. */
  received: string;
  /** Merger/demerger: new company ISIN. ISIN change: successor ISIN. */
  newIsin?: string;
  /** Merger/demerger: optional new company name when the ISIN is new to the catalogue. */
  newName?: string;
  /** Demerger: share of cost that goes to the new company (percent). */
  costPct?: string;
}

/** The form's defaults: a 1-for-1 bonus, the most common one. */
export function emptyCorporateActionForm(today: string): CorporateActionFormValues {
  return {
    kind: "BONUS",
    exDate: today,
    recordDate: "",
    allotmentDate: "",
    held: "1",
    received: "1",
    newIsin: "",
    newName: "",
    costPct: "",
  };
}

function newCompanyFields(
  form: CorporateActionFormValues
): Record<string, string | null> {
  const isin = (form.newIsin ?? "").trim();
  const name = (form.newName ?? "").trim();
  const out: Record<string, string | null> = {};
  if (form.kind === "ISIN_CHANGE") {
    out.new_isin = isin || null;
    return out;
  }
  if (form.kind === "MERGER" || form.kind === "DEMERGER") {
    if (isin) out.new_isin = isin;
    if (name) out.new_name = name;
  }
  if (form.kind === "DEMERGER") {
    const pct = (form.costPct ?? "").trim();
    if (pct) out.new_cost_pct = pct;
  }
  return out;
}

/**
 * The body the API takes. For a bonus `ratio_num` is the new shares and `ratio_den` the shares held;
 * for a split/merger/demerger `ratio_num` is the new shares each `ratio_den` old shares became.
 * Numbers are sent as typed (trimmed) so the API's message is the one the form shows.
 */
export function corporateActionBody(
  form: CorporateActionFormValues,
  instrumentId?: number
): Record<string, string | number | null> {
  const body: Record<string, string | number | null> = {
    action_kind: form.kind,
    ex_date: form.exDate.trim(),
    record_date: form.kind === "BONUS" ? form.recordDate.trim() || null : null,
    allotment_date: form.kind === "BONUS" && form.allotmentDate.trim() ? form.allotmentDate.trim() : null,
    ratio_num: form.kind === "ISIN_CHANGE" ? "1" : form.received.trim(),
    ratio_den: form.kind === "ISIN_CHANGE" ? "1" : form.held.trim(),
  };
  Object.assign(body, newCompanyFields(form));
  if (instrumentId !== undefined) body.instrument_id = instrumentId;
  return body;
}

/** The body of an edit: the kind and the instrument cannot change. */
export function corporateActionUpdateBody(
  form: CorporateActionFormValues
): Record<string, string | null> {
  const body: Record<string, string | null> = {
    ex_date: form.exDate.trim(),
    record_date: form.kind === "BONUS" ? form.recordDate.trim() || null : null,
    allotment_date: form.kind === "BONUS" && form.allotmentDate.trim() ? form.allotmentDate.trim() : null,
    ratio_num: form.kind === "ISIN_CHANGE" ? "1" : form.received.trim(),
    ratio_den: form.kind === "ISIN_CHANGE" ? "1" : form.held.trim(),
  };
  Object.assign(body, newCompanyFields(form));
  return body;
}

/** Whether every field the preview needs has something in it. */
export function readyForPreview(
  form: CorporateActionFormValues,
  requireRecordDate = false
): boolean {
  if (form.kind === "ISIN_CHANGE") {
    return Boolean(form.exDate.trim() && (form.newIsin ?? "").trim());
  }
  if (form.kind === "MERGER") {
    return Boolean(
      form.exDate.trim() &&
        form.held.trim() &&
        form.received.trim() &&
        ((form.newIsin ?? "").trim() || (form.newName ?? "").trim())
    );
  }
  if (form.kind === "DEMERGER") {
    return Boolean(
      form.exDate.trim() &&
        form.held.trim() &&
        form.received.trim() &&
        ((form.newIsin ?? "").trim() ||
          (form.newName ?? "").trim() ||
          (form.costPct ?? "").trim())
    );
  }
  return Boolean(
    form.exDate.trim() &&
      form.held.trim() &&
      form.received.trim() &&
      (!requireRecordDate || form.kind !== "BONUS" || form.recordDate.trim())
  );
}

/** "1 share" / "2 shares", or "1 unit" / "2 units" for a mutual fund. */
export function unitWord(count: string, wholeUnits = true): string {
  const base = wholeUnits ? "share" : "unit";
  return count.trim() === "1" ? base : `${base}s`;
}

/** "1 share" / "2 shares" (kept for callers that only deal in shares). */
export function sharesWord(count: string, wholeUnits = true): string {
  return unitWord(count, wholeUnits);
}

/** Units as the API sends them ("22", "7.5") with Indian digit grouping. */
export function formatUnits(units: string): string {
  const n = Number(units);
  if (!Number.isFinite(n)) return units;
  return n.toLocaleString("en-IN", { maximumFractionDigits: 4 });
}

function costShareFromSaved(saved: {
  new_cost_pct?: string | null;
  retained_cost_pct?: string | null;
}): string {
  const raw = saved.new_cost_pct ?? null;
  if (raw !== null && raw !== undefined && raw !== "") return raw;
  const kept = saved.retained_cost_pct;
  if (kept === null || kept === undefined || kept === "") return "";
  const n = 100 - Number(kept);
  return Number.isFinite(n) ? String(Number(n.toFixed(4))) : "";
}

/** The stored body of a saved action as form values, to edit it. */
export function formFromSaved(saved: {
  action_kind: string;
  ex_date: string;
  record_date?: string | null;
  allotment_date: string | null;
  ratio_num: string;
  ratio_den: string;
  new_isin?: string | null;
  new_name?: string | null;
  retained_cost_pct?: string | null;
  new_cost_pct?: string | null;
}): CorporateActionFormValues {
  const kind: CorporateActionKind =
    saved.action_kind === "SPLIT"
      ? "SPLIT"
      : saved.action_kind === "DEMERGER"
        ? "DEMERGER"
        : saved.action_kind === "MERGER"
          ? "MERGER"
          : saved.action_kind === "ISIN_CHANGE"
            ? "ISIN_CHANGE"
            : "BONUS";
  const base = {
    kind,
    exDate: saved.ex_date,
    allotmentDate: saved.allotment_date ?? "",
    held: saved.ratio_den,
    received: saved.ratio_num,
  } as unknown as CorporateActionFormValues;
  const withRecord = { ...base, recordDate: saved.record_date ?? "" };
  if (saved.record_date === undefined && (kind === "BONUS" || kind === "SPLIT")) {
    return base;
  }
  if (kind === "BONUS" || kind === "SPLIT") return withRecord;
  return {
    ...withRecord,
    newIsin: saved.new_isin ?? "",
    newName: saved.new_name ?? "",
    costPct: kind === "DEMERGER" ? costShareFromSaved(saved) : "",
  };
}

/** A statement bonus credit's suggested bonus form values (issue #125). */
export interface BonusCreditPrefill {
  credit_date: string;
  ex_date?: string | null;
  record_date?: string | null;
  allotment_date: string;
  ratio_num: string;
  ratio_den: string;
  units: string;
  account_labels?: string[];
}

/** The existing bonus form filled from a statement credit; ex-date and record date are left empty. */
export function formFromBonusCreditPrefill(prefill: BonusCreditPrefill): CorporateActionFormValues {
  return {
    kind: "BONUS",
    exDate: prefill.ex_date ?? "",
    recordDate: prefill.record_date ?? "",
    allotmentDate: prefill.allotment_date,
    held: prefill.ratio_den,
    received: prefill.ratio_num,
    newIsin: "",
    newName: "",
    costPct: "",
  };
}

/** Kinds this form can add or edit (an ISIN change is deleted and added again). */
export function isEditableActionKind(kind: string): boolean {
  return kind === "BONUS" || kind === "SPLIT" || kind === "DEMERGER" || kind === "MERGER";
}

/** The word for an action kind in sentences and confirmations. */
export function actionKindWord(kind: string): string {
  if (kind === "BONUS") return "bonus";
  if (kind === "SPLIT") return "split";
  if (kind === "DEMERGER") return "demerger";
  if (kind === "MERGER") return "merger";
  if (kind === "ISIN_CHANGE") return "ISIN change";
  return kind.toLowerCase();
}

/** The last date a bonus's allotment date may be: today + the backend's lead-day limit. */
export function maxAllotmentDate(today: string, leadDays: number): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(today);
  if (!m) return today;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  d.setUTCDate(d.getUTCDate() + leadDays);
  return d.toISOString().slice(0, 10);
}

/** The earliest ex-date the server accepts (it refuses anything before 1 Jan 1990). */
export const EARLIEST_ACTION_DATE = new Date(Date.UTC(1990, 0, 1)).toISOString().slice(0, 10);
