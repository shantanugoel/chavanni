import React, { useEffect, useId, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import {
  actionKindWord,
  corporateActionBody,
  corporateActionUpdateBody,
  EARLIEST_ACTION_DATE,
  emptyCorporateActionForm,
  formatUnits,
  formFromBonusCreditPrefill,
  formFromSaved,
  isEditableActionKind,
  maxAllotmentDate,
  readyForPreview,
  unitWord,
  type BonusCreditPrefill,
  type CorporateActionFormValues,
  type CorporateActionKind,
} from "../../lib/corporateAction";
import { formatDayMonth, formatIstDate, todayIst } from "../../lib/istDate";
import { makeSaveKey } from "../../lib/saveKey";
import { Money } from "../money/Money";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";
import { IconButton } from "../ui/IconButton";
import { AlertIcon, EditIcon, PlusIcon, TrashIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type CorporateActionDto = components["schemas"]["CorporateActionDto"];
type PreviewResponse = components["schemas"]["CorporateActionPreviewResponse"];

const JSON_HEADERS = { "Content-Type": "application/json" };

const KIND_OPTIONS: Array<{ value: CorporateActionKind; label: string }> = [
  { value: "BONUS", label: "Bonus" },
  { value: "SPLIT", label: "Split or consolidation" },
  { value: "DEMERGER", label: "Demerger" },
  { value: "MERGER", label: "Merger (shares only)" },
  { value: "ISIN_CHANGE", label: "ISIN change" },
];

interface CorporateActionsProps {
  instrumentId: number;
  /** The saved, live actions of this holding (from the holding detail). */
  actions: CorporateActionDto[];
  canAdd: boolean;
  /** True for shares/ETFs (whole units, called shares); false for mutual fund units. */
  wholeUnits: boolean;
  /** The backend's max days after today for a bonus's allotment date. */
  allotmentLeadDays: number;
  /** Opaque PAN id of the scope bar, or undefined for the whole family. */
  selectedPan?: string;
  privacy: boolean;
  /** Statement bonus credits with no saved bonus action (#125). */
  bonusCreditPrefills?: BonusCreditPrefill[];
  /** Shared notes where the saved bonus and statement credits differ by 1 unit or more. */
  bonusCreditNotes?: string[];
  /** When set, open the bonus form prefilled from the credit with this date. */
  openBonusCreditDate?: string | null;
  onOpenedBonusCredit?: () => void;
  /** Reload holdings after a change. */
  onChanged: () => Promise<void>;
}

function errorText(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

const UnitsChange: React.FC<{ before: string; after: string }> = ({ before, after }) => (
  <span className="inline-flex flex-wrap items-center justify-end gap-x-1 font-mono">
    <span>{formatUnits(before)}</span>
    <span aria-label="becomes">→</span>
    <strong>{formatUnits(after)}</strong>
  </span>
);

const CostChange: React.FC<{
  before: string | null;
  after: string | null;
  privacy: boolean;
  beforeUnits?: string;
  afterUnits?: string;
  wholeUnits?: boolean;
}> = ({ before, after, privacy, beforeUnits, afterUnits, wholeUnits = true }) => {
  const empty = wholeUnits ? "no shares" : "no units";
  const unknown = (
    <span className="text-ink-muted" title="At least one lot has no known cost">
      cost unknown
    </span>
  );
  const showBefore =
    before === null && beforeUnits === "0" ? (
      <span className="text-ink-muted">{empty}</span>
    ) : before === null ? (
      unknown
    ) : (
      <Money value={before} privacy={privacy} decimals={2} />
    );
  const showAfter =
    after === null && afterUnits === "0" ? (
      <span className="text-ink-muted">{empty}</span>
    ) : after === null ? (
      unknown
    ) : (
      <span className="font-medium"><Money value={after} privacy={privacy} decimals={2} /></span>
    );
  return (
    <span className="inline-flex flex-wrap items-center justify-end gap-x-1">
      {showBefore}
      <span aria-label="becomes">→</span>
      {showAfter}
    </span>
  );
};

/** What the action does to each account, worked out by the same code that saving uses. */
export const PreviewTable: React.FC<{
  preview: PreviewResponse;
  privacy: boolean;
  heading: string;
  wholeUnits?: boolean;
  actionKind?: string;
}> = ({ preview, privacy, heading, wholeUnits = true, actionKind }) => (
  <div className="space-y-2" aria-live="polite">
    <div className="text-2xs font-medium text-ink-muted">{heading}</div>
    {preview.accounts.length > 0 && (
      <div className="text-sm">
        Units held: <UnitsChange before={preview.units_before} after={preview.units_after} />
        {preview.multiple !== null && preview.units_before !== preview.units_after && (
          <span className="text-ink-muted"> ({preview.multiple}×)</span>
        )}
      </div>
    )}
    {preview.warnings.map((w) => (
      <div
        key={w}
        role="note"
        className="flex gap-1.5 p-2 rounded-sm border border-warning/60 bg-warning-soft text-xs"
      >
        <AlertIcon className="w-3.5 h-3.5 mt-0.5 shrink-0 text-warning" aria-hidden />
        <span>{w}</span>
      </div>
    ))}
    {(preview.companies ?? []).length > 0 && (
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
        {(preview.companies ?? []).map((c) => (
          <div
            key={`${c.role}-${c.name}`}
            className="p-2 rounded-sm border border-rule bg-surface-sunken space-y-1"
          >
            <div className="font-medium">
              {actionKind === "ISIN_CHANGE"
                ? c.role === "old"
                  ? "Old ISIN"
                  : "New ISIN"
                : c.role === "old"
                  ? "Old company"
                  : "New company"}
            </div>
            <div className="text-ink-muted break-words">
              {c.name}
              {c.isin && <> (<span className="font-mono">{c.isin}</span>)</>}
            </div>
            <div>
              Units: <UnitsChange before={c.units_before} after={c.units_after} />
            </div>
            <div>
              Average cost:{" "}
              <CostChange
                before={c.avg_cost_before ?? null}
                after={c.avg_cost_after ?? null}
                privacy={privacy}
                beforeUnits={c.units_before}
                afterUnits={c.units_after}
              />
            </div>
          </div>
        ))}
      </div>
    )}
    {preview.accounts.length > 0 && (
      <ScrollArea label="Corporate action preview">
        <table className="cv-ledger-table cv-ledger-table-compact">
          <thead>
            <tr>
              <th>Account</th>
              <th className="num">Units</th>
              <th className="num">Average cost</th>
            </tr>
          </thead>
          <tbody>
            {preview.accounts.map((a) => (
              <React.Fragment key={a.account_label}>
                <tr>
                  <td className="whitespace-normal break-all">{a.account_label}</td>
                  <td className="num">
                    <UnitsChange before={a.units_before} after={a.units_after} />
                  </td>
                  <td className="num">
                    <CostChange
                      before={a.avg_cost_before}
                      after={a.avg_cost_after}
                      privacy={privacy}
                      beforeUnits={a.units_before}
                      afterUnits={a.units_after}
                      wholeUnits={wholeUnits}
                    />
                  </td>
                </tr>
                {a.fraction_note && (
                  <tr>
                    <td colSpan={3} className="whitespace-normal text-xs text-ink-muted">
                      {formatUnits(a.bonus_credited ?? "")} new{" "}
                      {unitWord(a.bonus_credited ?? "", wholeUnits)} credited. {a.fraction_note}
                    </td>
                  </tr>
                )}
              </React.Fragment>
            ))}
          </tbody>
        </table>
      </ScrollArea>
    )}
    {preview.date_used_note && (
      <p className="max-w-prose text-xs text-ink-muted leading-snug">{preview.date_used_note}</p>
    )}
    {preview.record_date_note && (
      <p className="max-w-prose text-xs text-ink-muted leading-snug">{preview.record_date_note}</p>
    )}
  </div>
);

interface FormProps {
  instrumentId: number;
  editing: CorporateActionDto | null;
  prefill?: BonusCreditPrefill | null;
  selectedPan?: string;
  privacy: boolean;
  wholeUnits: boolean;
  allotmentLeadDays: number;
  onSaved: () => Promise<void>;
  onCancel: () => void;
}

const ActionForm: React.FC<FormProps> = ({
  instrumentId,
  editing,
  prefill,
  selectedPan,
  privacy,
  wholeUnits,
  allotmentLeadDays,
  onSaved,
  onCancel,
}) => {
  const today = todayIst();
  const maxAllotment = maxAllotmentDate(today, allotmentLeadDays);
  const [saveKey, setSaveKey] = useState(() => makeSaveKey());
  const [form, setForm] = useState<CorporateActionFormValues>(() =>
    editing
      ? formFromSaved(editing)
      : prefill
      ? formFromBonusCreditPrefill(prefill)
      : emptyCorporateActionForm(today)
  );
  const requireRecordDate = prefill !== null && form.kind === "BONUS";
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const uid = useId();

  const bonus = form.kind === "BONUS";
  const isinChange = form.kind === "ISIN_CHANGE";
  const shareAction = form.kind === "MERGER" || form.kind === "DEMERGER";
  const ratio = Number(form.received) / Number(form.held);
  // A bonus of 2 new for 1 held triples the holding: ask for a tick before it can be saved.
  const needsTick = bonus && Number.isFinite(ratio) && ratio >= 2;

  const set = (patch: Partial<CorporateActionFormValues>) => {
    setConfirmed(false);
    setSaveError(null);
    setForm((f) => ({ ...f, ...patch }));
  };

  useEffect(() => {
    if (!readyForPreview(form, requireRecordDate)) {
      setPreview(null);
      setPreviewError(null);
      return;
    }
    const ac = new AbortController();
    setPreviewing(true);
    const timer = window.setTimeout(async () => {
      const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
      try {
        const res = await apiJson<PreviewResponse>(`/api/corporate-actions/preview${qs}`, {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({
            ...corporateActionBody(form, editing?.instrument_id ?? instrumentId),
            replaces_id: editing?.id ?? null,
          }),
          signal: ac.signal,
        });
        setPreview(res);
        setPreviewError(null);
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setPreview(null);
        setPreviewError(errorText(err, "Could not work out the effect."));
      } finally {
        if (!ac.signal.aborted) setPreviewing(false);
      }
    }, 300);
    return () => {
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [form, instrumentId, editing?.id, editing?.instrument_id, selectedPan, requireRecordDate]);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setSaveError(null);
    try {
      if (editing) {
        await apiJson(`/api/corporate-actions/${editing.id}`, {
          method: "PUT",
          headers: JSON_HEADERS,
          body: JSON.stringify({ ...corporateActionUpdateBody(form), save_key: saveKey }),
        });
      } else {
        await apiJson("/api/corporate-actions", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ ...corporateActionBody(form, instrumentId), save_key: saveKey }),
        });
      }
      setSaveKey(makeSaveKey());
      await onSaved();
    } catch (err) {
      setSaveError(errorText(err, "Failed to save corporate action"));
    } finally {
      setSaving(false);
    }
  };

  const canSave = preview !== null && !previewing && !saving && (!needsTick || confirmed);

  return (
    <form
      onSubmit={save}
      aria-label={editing ? "Edit corporate action" : "Add corporate action"}
      className="p-3 rounded-md border border-rule-strong bg-surface space-y-3 text-sm"
    >
      <div className="font-medium text-sm">{editing ? "Edit corporate action" : "Add a corporate action"}</div>
      {saveError && (
        <div
          role="alert"
          className="p-2 rounded-sm border border-error bg-error-soft text-error"
        >
          {saveError}
        </div>
      )}
      <label className="block space-y-0.5">
        <span className="block text-2xs text-ink-muted">What happened</span>
        <Select
          value={form.kind}
          disabled={editing !== null}
          onChange={(e) => {
            const kind = e.target.value as CorporateActionKind;
            const received =
              kind === "SPLIT" ? "5" : kind === "ISIN_CHANGE" ? "1" : "1";
            set({ kind, received, held: "1" });
          }}
          fieldSize="sm"
        >
          {KIND_OPTIONS.map((k) => (
            <option key={k.value} value={k.value}>
              {k.label}
            </option>
          ))}
        </Select>
      </label>

      {bonus ? (
        <fieldset className="space-y-1">
          <legend className="sr-only">Bonus ratio</legend>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm">
            <span>You received</span>
            <Input
              id={`${uid}-received`}
              aria-label={wholeUnits ? "New shares received" : "New units received"}
              type="text"
              inputMode="decimal"
              value={form.received}
              onChange={(e) => set({ received: e.target.value })}
              fieldSize="sm"
                      mono className="w-16 text-center"
            />
            <span>new {unitWord(form.received, wholeUnits)} for every</span>
            <Input
              id={`${uid}-held`}
              aria-label={wholeUnits ? "Shares held for each bonus" : "Units held for each bonus"}
              type="text"
              inputMode="decimal"
              value={form.held}
              onChange={(e) => set({ held: e.target.value })}
              fieldSize="sm"
                      mono className="w-16 text-center"
            />
            <span>held</span>
          </div>
          <p className="max-w-prose text-xs text-ink-muted">
            A 1-for-1 bonus doubles your holding: 100 {wholeUnits ? "shares become 200" : "units become 200"}.
          </p>
        </fieldset>
      ) : isinChange ? (
        <fieldset className="space-y-1">
          <legend className="sr-only">ISIN change</legend>
          <label className="block space-y-0.5">
            <span className="block text-2xs text-ink-muted">New ISIN</span>
            <Input
              aria-label="New ISIN"
              type="text"
              value={form.newIsin ?? ""}
              onChange={(e) => set({ newIsin: e.target.value.toUpperCase() })}
              placeholder="INE040A01034"
              fieldSize="sm"
                      className="w-full"
            />
          </label>
          <p className="max-w-prose text-xs text-ink-muted leading-snug">
            The old and new ISIN read as one holding, with the same history, prices and lots. If the
            new ISIN already exists as its own instrument, the two are joined; existing rows stay
            where they were recorded, and deleting this action separates them again.
          </p>
        </fieldset>
      ) : (
        <fieldset className="space-y-1">
          <legend className="sr-only">Ratio</legend>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm">
            <span>Each</span>
            <Input
              id={`${uid}-held`}
              aria-label={wholeUnits ? "Old shares" : "Old units"}
              type="text"
              inputMode="decimal"
              value={form.held}
              onChange={(e) => set({ held: e.target.value })}
              fieldSize="sm"
                      mono className="w-16 text-center"
            />
            <span>old {unitWord(form.held, wholeUnits)} {form.kind === "DEMERGER" ? "received" : "became"}</span>
            <Input
              id={`${uid}-received`}
              aria-label={wholeUnits ? "New shares" : "New units"}
              type="text"
              inputMode="decimal"
              value={form.received}
              onChange={(e) => set({ received: e.target.value })}
              fieldSize="sm"
                      mono className="w-16 text-center"
            />
            <span>new {unitWord(form.received, wholeUnits)}</span>
          </div>
          <p className="max-w-prose text-xs text-ink-muted">
            {form.kind === "SPLIT"
              ? `A 10 to 1 face-value split: each 1 old ${wholeUnits ? "share" : "unit"} became 10 new ${wholeUnits ? "shares" : "units"}.`
              : form.kind === "MERGER"
                ? "Merger paid only in shares of an Indian company: each old share becomes the given number of new-company shares. Total cost and original dates stay with the lots."
                : "Demerger: the new company gets the stated share of cost and new shares; the old shares keep the rest. Without the new company the new holding is missing."}
          </p>
        </fieldset>
      )}

      {shareAction && (
        <fieldset className="space-y-2">
          <legend className="sr-only">New company</legend>
          <div className={`grid gap-2 grid-cols-1 ${form.kind === "DEMERGER" ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">
                New company ISIN{form.kind === "MERGER" ? "" : " (optional)"}
              </span>
              <Input
                aria-label="New company ISIN"
                type="text"
                value={form.newIsin ?? ""}
                onChange={(e) => set({ newIsin: e.target.value.toUpperCase() })}
                placeholder="INE..."
                fieldSize="sm"
                      className="w-full"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">New company name (optional)</span>
              <Input
                aria-label="New company name"
                type="text"
                value={form.newName ?? ""}
                onChange={(e) => set({ newName: e.target.value })}
                placeholder="New Company Ltd"
                fieldSize="sm"
                      className="w-full"
              />
            </label>
            {form.kind === "DEMERGER" && (
              <label className="space-y-0.5">
                <span className="block text-2xs text-ink-muted">
                  Share of cost to new company (%)
                </span>
                <Input
                  aria-label="Share of cost to new company"
                  type="text"
                  inputMode="decimal"
                  value={form.costPct ?? ""}
                  onChange={(e) => set({ costPct: e.target.value })}
                  placeholder="25"
                  fieldSize="sm"
                      className="w-full"
                />
                <span className="block text-xs text-ink-muted leading-snug">
                  Where to find it: the share of cost stated in the company&apos;s notice to
                  shareholders about the demerger.
                </span>
              </label>
            )}
          </div>
          {form.kind === "MERGER" && (
            <label className="flex items-start gap-2 text-xs text-ink-muted">
              <input type="checkbox" checked readOnly className="mt-0.5" />
              <span>Paid only in shares. Cash or other consideration is refused.</span>
            </label>
          )}
        </fieldset>
      )}

      <div className={`grid gap-2 grid-cols-1 ${bonus ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
        <label className="space-y-0.5">
          <span className="block text-2xs text-ink-muted">
            Ex-date{requireRecordDate ? " (required)" : ""}
          </span>
          <Input
            type="date"
            value={form.exDate}
            required={requireRecordDate}
            min={EARLIEST_ACTION_DATE}
            max={today}
            onChange={(e) => set({ exDate: e.target.value })}
            fieldSize="sm"
            className="w-full"
          />
        </label>
        {bonus && (
          <label className="space-y-0.5">
            <span className="block text-2xs text-ink-muted">
              {requireRecordDate ? "Record date (required)" : "Record date (optional)"}
            </span>
            <Input
              type="date"
              value={form.recordDate}
              required={requireRecordDate}
              min={EARLIEST_ACTION_DATE}
              max={maxAllotment}
              onChange={(e) => set({ recordDate: e.target.value })}
              fieldSize="sm"
              className="w-full"
            />
          </label>
        )}
        {bonus && (
          <label className="space-y-0.5">
            <span className="block text-2xs text-ink-muted">Allotment date (optional)</span>
            <Input
              type="date"
              value={form.allotmentDate}
              min={form.exDate || EARLIEST_ACTION_DATE}
              max={maxAllotment}
              onChange={(e) => set({ allotmentDate: e.target.value })}
              fieldSize="sm"
              className="w-full"
            />
          </label>
        )}
      </div>
      {bonus && (
        <p className="max-w-prose text-xs text-ink-muted leading-snug">
          The new shares count from the allotment date, which starts their holding period. Without it the
          ex-date is used. Whole shares are credited; a fraction is left out. Bonus-stripping limits
          count from the record date; without one the ex-date is used and the tax row says so.
        </p>
      )}
      {isinChange && (
        <p className="max-w-prose text-xs text-ink-muted leading-snug">
          Old statements and imports still find this holding under its old ISIN. Nothing is moved.
        </p>
      )}

      {previewError && (
        <div
          role="alert"
          className="p-2 rounded-sm border border-error bg-error-soft text-error"
        >
          {previewError}
        </div>
      )}
      {preview && (
        <PreviewTable
          preview={preview}
          privacy={privacy}
          heading="What this will do"
          wholeUnits={wholeUnits}
          actionKind={form.kind}
        />
      )}
      {previewing && !preview && <p className="max-w-prose text-xs text-ink-muted">Working out the effect…</p>}

      {needsTick && preview && (
        <label className="flex items-start gap-2 p-2 rounded-sm border border-warning/60 text-xs">
          <input
            type="checkbox"
            checked={confirmed}
            onChange={(e) => setConfirmed(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            Yes, {form.received} new for every {form.held} held is what the company announced.
          </span>
        </label>
      )}

      <div className="flex items-center gap-2">
        <Button
          type="submit"
          disabled={!canSave}
          variant="primary"
          size="sm"
        >
          {saving ? "Saving…" : editing ? "Save changes" : "Save corporate action"}
        </Button>
        <Button onClick={onCancel} variant="secondary" size="xs">
          Cancel
        </Button>
      </div>
    </form>
  );
};

const SavedAction: React.FC<{
  action: CorporateActionDto;
  busy: boolean;
  wholeUnits: boolean;
  onEdit: () => void;
  onDelete: () => void;
}> = ({ action, busy, wholeUnits, onEdit, onDelete }) => {
  const today = todayIst();
  return (
    <li className="p-2.5 rounded-md border border-rule bg-surface space-y-1.5 text-xs">
      <div className="flex items-start justify-between gap-2">
        <div className="font-medium text-sm">{action.description}</div>
        <div className="flex items-center gap-1 shrink-0">
          {isEditableActionKind(action.action_kind) && (
            <IconButton
              disabled={busy}
              onClick={onEdit}
              aria-label={`Edit ${action.description}`}
              appearance="outline"
              size="sm"
            >
              <EditIcon className="w-3.5 h-3.5" />
            </IconButton>
          )}
          <IconButton
            disabled={busy}
            onClick={onDelete}
            aria-label={`Delete ${action.description}`}
            tone="danger"
            appearance="outline"
            size="sm"
          >
            <TrashIcon className="w-3.5 h-3.5" />
          </IconButton>
        </div>
      </div>
      <div className="text-ink-muted">
        Ex-date <span className="font-mono">{action.ex_date}</span>
        {action.action_kind === "BONUS" && (
          <>
            {" · "}
            {action.record_date ? (
              <>
                Record <span className="font-mono">{action.record_date}</span>
              </>
            ) : (
              <>No record date (ex-date used)</>
            )}
          </>
        )}
        {action.action_kind === "BONUS" &&
          (action.allotment_date ? (
            <>
              {" "}
              · Allotted <span className="font-mono">{action.allotment_date}</span>
            </>
          ) : (
            <> · No allotment date</>
          ))}
        {" · "}
        {action.source_label}
      </div>
      {action.date_used_note && (
        <p className="max-w-prose text-xs text-ink-muted leading-snug">{action.date_used_note}</p>
      )}
      {action.action_kind === "BONUS" && action.record_date_note && (
        <p className="max-w-prose text-xs text-ink-muted leading-snug">{action.record_date_note}</p>
      )}
      {action.effects.length > 0 && (
        <ul className="space-y-1 text-xs">
          {action.effects.map((e) => {
            const pending = e.credited_on > today;
            return (
              <li key={e.account_label}>
                <span className="font-medium">{e.account_label}:</span> held {formatUnits(e.units_held)},{" "}
                {pending ? "will get" : "got"}{" "}
                <strong>
                  {formatUnits(e.credited_units)} new {unitWord(e.credited_units, wholeUnits)}
                </strong>
                {pending ? ` on ${formatDayMonth(e.credited_on)}` : ""}
                {e.note && <span className="block text-ink-muted">{e.note}</span>}
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
};

const HistoryList: React.FC<{ instrumentId: number; selectedPan?: string; version: number }> = ({
  instrumentId,
  selectedPan,
  version,
}) => {
  const [rows, setRows] = useState<CorporateActionDto[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const ac = new AbortController();
    const pan = selectedPan ? `&pan_id=${encodeURIComponent(selectedPan)}` : "";
    apiJson<CorporateActionDto[]>(
      `/api/corporate-actions?instrument_id=${instrumentId}&include_history=true${pan}`,
      { signal: ac.signal }
    )
      .then((res) => setRows(res.filter((r) => r.status !== "live")))
      .catch((err) => {
        if ((err as { name?: string })?.name !== "AbortError") setError(errorText(err, "Could not load the history."));
      });
    return () => ac.abort();
  }, [instrumentId, selectedPan, version]);
  if (error) return <p className="text-xs text-error">{error}</p>;
  if (rows === null) return <p className="max-w-prose text-xs text-ink-muted">Loading…</p>;
  if (rows.length === 0) return <p className="max-w-prose text-xs text-ink-muted">Nothing was changed or deleted.</p>;
  return (
    <ul className="space-y-1.5 text-xs">
      {[...rows]
        .sort((a, b) => (b.retired_at ?? "").localeCompare(a.retired_at ?? ""))
        .map((r) => (
          <li key={r.id} className="p-2 rounded-sm border border-dashed border-rule">
            <span className="font-medium">{r.status === "deleted" ? "Deleted" : "Changed"}</span>{" "}
            {r.retired_at ? formatIstDate(r.retired_at) : ""}: {r.description}, ex-date{" "}
            <span className="font-mono">{r.ex_date}</span>
            {r.action_kind === "BONUS" && r.record_date && (
              <>
                , record date <span className="font-mono">{r.record_date}</span>
              </>
            )}
            {r.allotment_date && (
              <>
                , allotted <span className="font-mono">{r.allotment_date}</span>
              </>
            )}
            <span className="block text-2xs text-ink-muted">
              {r.source_label}, saved {formatIstDate(r.created_at)}
            </span>
          </li>
        ))}
    </ul>
  );
};

/** Corporate actions of one holding: list, add, edit, delete, and the history of changes. */
export const CorporateActions: React.FC<CorporateActionsProps> = ({
  instrumentId,
  actions,
  canAdd,
  wholeUnits,
  allotmentLeadDays,
  selectedPan,
  privacy,
  bonusCreditPrefills = [],
  bonusCreditNotes = [],
  openBonusCreditDate = null,
  onOpenedBonusCredit,
  onChanged,
}) => {
  const [formFor, setFormFor] = useState<"new" | number | null>(null);
  const [prefill, setPrefill] = useState<BonusCreditPrefill | null>(null);
  const [deleting, setDeleting] = useState<CorporateActionDto | null>(null);
  const [deletePreview, setDeletePreview] = useState<PreviewResponse | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    setFormFor(null);
    setPrefill(null);
    setDeleting(null);
    setHistoryOpen(false);
  }, [instrumentId]);

  useEffect(() => {
    if (!openBonusCreditDate) return;
    const target =
      bonusCreditPrefills.find((p) => p.credit_date === openBonusCreditDate) ??
      bonusCreditPrefills[0];
    if (!target) return;
    setDeleting(null);
    setPrefill(target);
    setFormFor("new");
    onOpenedBonusCredit?.();
  }, [openBonusCreditDate, bonusCreditPrefills, onOpenedBonusCredit]);

  const startDelete = async (action: CorporateActionDto) => {
    setFormFor(null);
    setDeleting(action);
    setDeletePreview(null);
    setDeleteError(null);
    const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
    try {
      setDeletePreview(
        await apiJson<PreviewResponse>(`/api/corporate-actions/${action.id}/delete-preview${qs}`)
      );
    } catch (err) {
      setDeleteError(errorText(err, "Could not work out the effect."));
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      await apiJson(`/api/corporate-actions/${deleting.id}`, { method: "DELETE" });
      setDeleting(null);
      setVersion((v) => v + 1);
      await onChanged();
    } catch (err) {
      setDeleteError(errorText(err, "Failed to delete the corporate action."));
    } finally {
      setDeleteBusy(false);
    }
  };

  const editing = typeof formFor === "number" ? (actions.find((a) => a.id === formFor) ?? null) : null;

  return (
    <section className="space-y-2" aria-label="Corporate actions">
      <div className="flex items-center justify-between">
        <h4 className="font-medium text-sm">Corporate actions ({actions.length})</h4>
        {canAdd && formFor === null && (
          <Button
            onClick={() => {
              setDeleting(null);
              setPrefill(null);
              setFormFor("new");
            }}
            variant="link"
            size="xs"
          >
            <PlusIcon className="w-3 h-3" aria-hidden />
            Add corporate action
          </Button>
        )}
      </div>

      {(bonusCreditPrefills.length > 0 || bonusCreditNotes.length > 0) && formFor === null && (
        <div
          role="note"
          className="p-2.5 rounded-md border border-warning/50 bg-warning-soft text-xs space-y-1.5"
        >
          <div className="font-medium text-warning">
            Statement bonus credit
          </div>
          {bonusCreditPrefills.length > 0 && (
            <p className="max-w-prose text-ink-muted leading-snug">
              A bonus credit from a statement has no saved bonus action, so bonus stripping may apply
              to a loss around it. Save the bonus with its record date; matching statement credits
              are counted with the saved bonus, never added on top.
            </p>
          )}
          {bonusCreditNotes.map((note) => (
            <p key={note} className="text-ink-muted leading-snug">
              {note}
            </p>
          ))}
          <ul className="space-y-1">
            {bonusCreditPrefills.map((p) => (
              <li key={`${p.credit_date}-${p.account_labels?.join(",") ?? ""}`} className="flex flex-wrap items-center gap-2">
                <span>
                  {formatUnits(p.units)} {unitWord(p.units, wholeUnits)} credited on{" "}
                  <span className="font-mono">{p.credit_date}</span>
                  {(p.account_labels?.length ?? 0) > 0 && (
                    <span className="block text-2xs text-ink-muted">
                      {p.account_labels?.join(", ")}
                    </span>
                  )}
                </span>
                <Button
                  onClick={() => {
                    setDeleting(null);
                    setPrefill(p);
                    setFormFor("new");
                  }}
                  variant="primary"
                  size="xs"
                >
                  Save bonus with record date
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {formFor !== null && (editing !== null || formFor === "new") && (
        <ActionForm
          key={formFor === "new" ? `new-${prefill?.credit_date ?? "empty"}` : formFor}
          instrumentId={instrumentId}
          editing={editing}
          prefill={prefill}
          selectedPan={selectedPan}
          privacy={privacy}
          wholeUnits={wholeUnits}
          allotmentLeadDays={allotmentLeadDays}
          onSaved={async () => {
            setFormFor(null);
            setPrefill(null);
            setVersion((v) => v + 1);
            await onChanged();
          }}
          onCancel={() => {
            setFormFor(null);
            setPrefill(null);
          }}
        />
      )}

      {actions.length === 0 && formFor === null && (
        <p className="max-w-prose text-xs text-ink-muted">No corporate action is saved for this holding.</p>
      )}
      <ul className="space-y-2">
        {actions.map((a) => (
          <React.Fragment key={a.id}>
            <SavedAction
              action={a}
              busy={deleteBusy}
              wholeUnits={wholeUnits}
              onEdit={() => {
                setDeleting(null);
                setPrefill(null);
                setFormFor(a.id);
              }}
              onDelete={() => void startDelete(a)}
            />
            {deleting?.id === a.id && (
              <li
                role="group"
                aria-label="Confirm delete"
                className="p-2.5 rounded-md border border-error/60 bg-surface space-y-2 text-xs"
              >
                <div className="font-medium">Delete this {actionKindWord(a.action_kind)}?</div>
                {deleteError && (
                  <div role="alert" className="text-error">
                    {deleteError}
                  </div>
                )}
                {deletePreview ? (
                  <PreviewTable
                    preview={deletePreview}
                    privacy={privacy}
                    heading="After deleting"
                    wholeUnits={wholeUnits}
                    actionKind={deleting.action_kind}
                  />
                ) : (
                  !deleteError && <p className="max-w-prose text-ink-muted">Working out the effect…</p>
                )}
                <p className="max-w-prose text-xs text-ink-muted leading-snug">
                  The lots go back to what they were before this action. It stays in the history below, and no
                  import will bring it back.
                </p>
                <div className="flex items-center gap-2">
                  <Button
                    onClick={() => void confirmDelete()}
                    disabled={deleteBusy || deletePreview === null}
                    variant="danger"
                    size="sm"
                  >
                    {deleteBusy ? "Deleting…" : "Delete"}
                  </Button>
                  <Button
                    onClick={() => setDeleting(null)}
                    variant="secondary"
                    size="xs"
                  >
                    Keep it
                  </Button>
                </div>
              </li>
            )}
          </React.Fragment>
        ))}
      </ul>

      <div>
        <Button
          aria-expanded={historyOpen}
          onClick={() => setHistoryOpen((v) => !v)}
          variant="link"
          size="xs"
        >
          {historyOpen ? "Hide earlier versions and deleted actions" : "Show earlier versions and deleted actions"}
        </Button>
        {historyOpen && (
          <div className="mt-1.5">
            <HistoryList instrumentId={instrumentId} selectedPan={selectedPan} version={version} />
          </div>
        )}
      </div>
    </section>
  );
};
