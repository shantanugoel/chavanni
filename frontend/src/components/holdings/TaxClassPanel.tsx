import React, { useCallback, useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { Money } from "../money/Money";

type Classification = components["schemas"]["InstrumentClassificationResponse"];
type Preview = components["schemas"]["ClassPreviewResponse"];
type Choice = components["schemas"]["TaxClassChoiceRequest"];
type PanDto = components["schemas"]["PanDto"];

export const CLASS_LABELS: Record<string, string> = {
  equity_oriented: "Equity-oriented fund",
  specified_mf: "Specified fund (s.50AA)",
  other: "Other fund",
};

const SOURCE_LABELS: Record<string, string> = {
  user: "set by you",
  amfi: "from the AMFI category",
  guess: "guessed — not verified",
  kind: "from what it is",
};

interface TaxClassPanelProps {
  instrumentId: number;
  privacy: boolean;
  pans?: PanDto[];
  /** Called after a choice is saved or removed, so every page reloads its figures. */
  onChanged: () => Promise<void>;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

/** The fund's tax class: who decided it, your own choice, and a preview of what a choice would change. */
export const TaxClassPanel: React.FC<TaxClassPanelProps> = ({ instrumentId, privacy, pans, onChanged }) => {
  const [info, setInfo] = useState<Classification | null>(null);
  const [draft, setDraft] = useState<Choice | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiJson<Classification>(`/api/instruments/${instrumentId}/classification`);
      setInfo(res);
      setErr(null);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not load the tax class.");
    }
  }, [instrumentId]);

  useEffect(() => {
    setInfo(null);
    setDraft(null);
    setPreview(null);
    void load();
  }, [load]);

  const url = `/api/instruments/${instrumentId}/classification`;

  const showPreview = async (choice: Choice | null) => {
    setBusy(true);
    setErr(null);
    try {
      setPreview(
        await apiJson<Preview>(`${url}/preview`, {
          method: "POST",
          headers: JSON_HEADERS,
          body: choice ? JSON.stringify(choice) : undefined,
        })
      );
    } catch (e) {
      setPreview(null);
      setErr(e instanceof Error ? e.message : "Could not preview.");
    } finally {
      setBusy(false);
    }
  };

  const change = (next: Choice) => {
    setDraft(next);
    void showPreview(next);
  };

  const save = async () => {
    if (!draft) return;
    setBusy(true);
    setErr(null);
    try {
      setInfo(await apiJson<Classification>(url, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(draft) }));
      setDraft(null);
      setPreview(null);
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save.");
    } finally {
      setBusy(false);
    }
  };

  const backToAutomatic = async () => {
    setBusy(true);
    setErr(null);
    try {
      setInfo(await apiJson<Classification>(url, { method: "DELETE" }));
      setDraft(null);
      setPreview(null);
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not go back to automatic.");
    } finally {
      setBusy(false);
    }
  };

  if (!info) return err ? <div role="alert" className="text-[12px] text-[var(--cv-loss)]">{err}</div> : null;
  if (!info.can_override) return null;

  const guessed =
    info.effective_sources.before_fy2025_26 === "guess" ||
    info.effective_sources.from_fy2025_26 === "guess";
  const shown = draft ?? info.effective;
  const panLabel = (panId: string) => {
    const p = pans?.find((x) => x.pan_id === panId);
    return p ? p.label : "";
  };

  const select = (field: keyof Choice, label: string) => (
    <label className="flex flex-col gap-1 text-[11px] text-[var(--cv-ink-muted)]">
      {label}
      <select
        className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12.5px] text-[var(--cv-ink)]"
        value={shown[field]}
        disabled={busy}
        onChange={(e) => change({ ...shown, [field]: e.target.value })}
      >
        {info.classes.map((c) => (
          <option key={c} value={c}>
            {CLASS_LABELS[c] ?? c}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <section
      aria-label="Tax class"
      className={`p-2.5 rounded-[6px] border text-[12px] space-y-2 ${
        guessed
          ? "border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)]"
          : "border-[var(--cv-rule)] bg-[var(--cv-surface)]"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-semibold">Tax class</div>
        <div className={guessed ? "font-semibold text-[var(--cv-warning)]" : "text-[var(--cv-ink-muted)]"}>
          {info.effective_sources.before_fy2025_26 === info.effective_sources.from_fy2025_26
            ? SOURCE_LABELS[info.effective_sources.before_fy2025_26] ??
              info.effective_sources.before_fy2025_26
            : `before 1 Apr 2025: ${
                SOURCE_LABELS[info.effective_sources.before_fy2025_26] ??
                info.effective_sources.before_fy2025_26
              }; from then: ${
                SOURCE_LABELS[info.effective_sources.from_fy2025_26] ??
                info.effective_sources.from_fy2025_26
              }`}
        </div>
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
        <dt className="text-[var(--cv-ink-muted)]">Sold before 1 Apr 2025</dt>
        <dd>{CLASS_LABELS[info.effective.before_fy2025_26] ?? info.effective.before_fy2025_26}</dd>
        <dt className="text-[var(--cv-ink-muted)]">Sold from 1 Apr 2025</dt>
        <dd>{CLASS_LABELS[info.effective.from_fy2025_26] ?? info.effective.from_fy2025_26}</dd>
      </dl>
      <p className="text-[var(--cv-ink-muted)] leading-snug">{info.automatic_note}</p>
      {info.user_override && (
        <p className="leading-snug">
          Your choice is used instead of the automatic class (
          {CLASS_LABELS[info.automatic.before_fy2025_26]} / {CLASS_LABELS[info.automatic.from_fy2025_26]}).
        </p>
      )}

      <details>
        <summary className="cursor-pointer font-semibold text-[var(--cv-accent)]">
          {info.user_override ? "Change your choice" : "Set the class yourself"}
        </summary>
        <div className="mt-2 space-y-2">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {select("before_fy2025_26", "Sold before 1 Apr 2025")}
            {select("from_fy2025_26", "Sold from 1 Apr 2025")}
          </div>
          {preview && (
            <div role="status" className="space-y-1.5">
              {preview.sales.length === 0 ? (
                <p className="text-[var(--cv-ink-muted)]">
                  No sale of this fund changes{preview.unchanged_sales > 0 ? ` (${preview.unchanged_sales} checked)` : ""}.
                </p>
              ) : (
                <>
                  <p className="font-semibold">
                    {preview.sales.length === 1 ? "1 sale changes" : `${preview.sales.length} sales change`}:
                  </p>
                  <ul className="space-y-0.5">
                    {preview.years.map((y) => (
                      <li key={`${y.pan_id}-${y.fy}`}>
                        FY {y.fy}
                        {panLabel(y.pan_id) ? ` · ${panLabel(y.pan_id)}` : ""}: estimated tax{" "}
                        <Money value={y.estimated_tax_before} privacy={privacy} decimals={2} /> →{" "}
                        <Money value={y.estimated_tax_after} privacy={privacy} decimals={2} />; slab-rate gain{" "}
                        <Money value={y.slab_gain_before} privacy={privacy} decimals={2} /> →{" "}
                        <Money value={y.slab_gain_after} privacy={privacy} decimals={2} />
                      </li>
                    ))}
                  </ul>
                  <ul className="space-y-0.5 text-[11.5px] text-[var(--cv-ink-muted)]">
                    {preview.sales.map((s) => (
                      <li key={`${s.sell_event_id}-${s.lot_id}`}>
                        <span className="font-mono-code">{s.sell_date}</span> · gain{" "}
                        <Money value={s.gain} privacy={privacy} decimals={2} /> · {s.before_term} {s.before_section}
                        {s.before_tax_rate_pct ? ` ${s.before_tax_rate_pct}%` : " slab"} → {s.after_term}{" "}
                        {s.after_section}
                        {s.after_tax_rate_pct ? ` ${s.after_tax_rate_pct}%` : " slab"}
                      </li>
                    ))}
                  </ul>
                  <p className="text-[11px] text-[var(--cv-ink-muted)]">
                    The estimate leaves out slab-rate gains (your slab is not known) and is not tax advice.
                  </p>
                </>
              )}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12px] font-semibold disabled:opacity-50" disabled={busy || !draft} onClick={() => void save()}>
              Save my choice
            </button>
            {info.user_override && (
              <button
                type="button"
                className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold disabled:opacity-50"
                disabled={busy}
                onClick={() => void backToAutomatic()}
              >
                Back to automatic
              </button>
            )}
            {info.user_override && (
              <button type="button" className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold disabled:opacity-50" disabled={busy} onClick={() => void showPreview(null)}>
                Preview going back
              </button>
            )}
          </div>
        </div>
      </details>
      {err && (
        <div role="alert" className="text-[var(--cv-loss)]">
          {err}
        </div>
      )}
    </section>
  );
};
