import React, { useEffect, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { apiJson } from "../../lib/api";
import { InfoTip } from "../common/InfoTip";
import { Money } from "../money/Money";

type FmvResponse = components["schemas"]["Fmv2018Response"];

interface Fmv2018PanelProps {
  instrumentId: number;
  fmv: string | null;
  sourceLabel: string | null;
  enteredByUser: boolean;
  privacy: boolean;
  /** True when a pre-Feb-2018 lot has no value and the user can enter one. */
  canEnter: boolean;
  /** Increment to open the entry form (from a data-quality fix link). */
  editSignal?: number;
  onChanged: () => Promise<void>;
}

/** The 31-Jan-2018 fair-market value: its source, and the user's own entry (issue #24). */
export const Fmv2018Panel: React.FC<Fmv2018PanelProps> = ({
  instrumentId,
  fmv,
  sourceLabel,
  enteredByUser,
  privacy,
  canEnter,
  editSignal = 0,
  onChanged,
}) => {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(fmv ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const shownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setEditing(false);
    setValue(fmv ?? "");
    setErr(null);
  }, [instrumentId, fmv]);

  useEffect(() => {
    if (editSignal > 0) {
      setValue(fmv ?? "");
      setErr(null);
      setEditing(true);
    }
  }, [editSignal, fmv]);

  if (fmv === null && !canEnter && !editing) return null;

  const url = `/api/instruments/${instrumentId}/fmv-2018`;

  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await apiJson<FmvResponse>(url, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fmv: value.trim() }),
      });
      setValue(res.fmv ?? "");
      setEditing(false);
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save the 31 Jan 2018 value.");
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await apiJson<FmvResponse>(url, { method: "DELETE" });
      setValue(res.fmv ?? "");
      setEditing(false);
      await onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not remove the 31 Jan 2018 value.");
    } finally {
      setBusy(false);
    }
  };

  const focusShown = () => {
    window.requestAnimationFrame(() => shownRef.current?.focus());
  };

  return (
    <section
      aria-label="31 Jan 2018 value"
      className="p-2.5 rounded-[6px] border border-[var(--cv-gold)]/40 bg-[var(--cv-gold-soft)]/50 text-[12px] space-y-2"
    >
      <div ref={shownRef} tabIndex={-1} className="outline-none flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1 text-[var(--cv-ink)]">
          <span>31 Jan 2018 FMV</span>
          <InfoTip term="GRANDFATHERING" />
        </span>
        {fmv !== null ? (
          <span className="font-semibold font-mono-code">
            <Money value={fmv} privacy={privacy} decimals={2} />
          </span>
        ) : (
          <span className="text-[var(--cv-ink-muted)]">Not known</span>
        )}
      </div>
      {fmv !== null && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11.5px] text-[var(--cv-ink-muted)]">
            {enteredByUser ? "Entered by you" : sourceLabel}
          </span>
          {!editing && (
            <span className="inline-flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setValue(fmv);
                  setErr(null);
                  setEditing(true);
                }}
                className="px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[11px] font-semibold disabled:opacity-50"
              >
                {enteredByUser ? "Edit" : "Change"}
              </button>
              {enteredByUser && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void remove().then(focusShown)}
                  className="px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[11px] font-semibold disabled:opacity-50"
                >
                  Remove
                </button>
              )}
            </span>
          )}
        </div>
      )}
      {fmv === null && !editing && canEnter && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11.5px] text-[var(--cv-ink-muted)]">
            Enter the value per share or unit as you hold it today; it is kept as entered by you.
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setValue("");
              setErr(null);
              setEditing(true);
            }}
            className="px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[11px] font-semibold disabled:opacity-50"
          >
            Enter value
          </button>
        </div>
      )}
      {err && (
        <div
          role="alert"
          className="p-2 rounded-[4px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)]"
        >
          {err}
        </div>
      )}
      {editing && (
        <form
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void save().then(() => {
              if (!err) focusShown();
            });
          }}
          className="space-y-2"
        >
          <label className="block space-y-0.5">
            <span className="block text-[11px] text-[var(--cv-ink-muted)]">
              Fair-market value per share or unit on 31 Jan 2018 (₹)
            </span>
            <input
              type="text"
              inputMode="decimal"
              placeholder="e.g. 2011.90"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
            />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              disabled={busy}
              className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold disabled:opacity-50"
            >
              {busy ? "Saving…" : "Save 31 Jan 2018 value"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setErr(null);
                setValue(fmv ?? "");
              }}
              className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)]"
            >
              Cancel
            </button>
          </div>
        </form>
      )}
    </section>
  );
};
