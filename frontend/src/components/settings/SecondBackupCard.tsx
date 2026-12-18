import { AlertTriangle, CheckCircle2, HardDrive } from "lucide-react";
import React, { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { ApiError } from "../../lib/api";
import { formatDayMonth, formatIst } from "../../lib/istDate";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type PreferencesUpdateResponse = components["schemas"]["PreferencesUpdateResponse"];

export interface SecondBackupCardProps {
  summary: SettingsSummaryResponse | null;
  onUpdatePreferences: (
    prefs: Record<string, string>,
    confirmBackupSecondDir?: boolean
  ) => Promise<PreferencesUpdateResponse>;
}

export const SecondBackupCard: React.FC<SecondBackupCardProps> = ({
  summary,
  onUpdatePreferences,
}) => {
  const saved = summary?.preferences?.backup_second_dir ?? "";
  const status = summary?.second_backup ?? null;
  const [draft, setDraft] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const [needsConfirm, setNeedsConfirm] = useState(false);

  useEffect(() => {
    setDraft(saved);
  }, [saved]);

  const save = async (value: string, confirm = false) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    setWarning(null);
    setNeedsConfirm(false);
    try {
      const res = await onUpdatePreferences(
        { backup_second_dir: value.trim() },
        confirm
      );
      setMessage(
        value.trim()
          ? "Second backup folder saved."
          : "Second backup folder cleared."
      );
      if (res.warning) setWarning(res.warning);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setNeedsConfirm(true);
      }
      setError(err instanceof Error ? err.message : "Failed to save the second backup folder");
    } finally {
      setBusy(false);
    }
  };

  const hasProblem = status?.status === "failed" || status?.status === "unavailable";
  return (
    <div className="cv-card p-5 space-y-3 text-[13px]">
      <div className="space-y-1">
        <h2 className="text-[15px] font-semibold flex items-center gap-1.5">
          <HardDrive className="w-4 h-4 text-[var(--cv-accent)]" />
          <span>Second backup folder</span>
        </h2>
        <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
          Optional extra copy, for example on a mounted drive. Set an existing folder and confirm:
          Chavanni writes a small marker with this installation&apos;s id once, so a drive that is
          not mounted is never silently replaced by a folder on the same disk. A missing marker is
          always a failure; to mark a new drive, save this setting again and confirm. The local
          backup still succeeds if this folder is unavailable, full or read-only, and Data Health
          shows the warning and the last good copy here.
        </p>
      </div>
      <div className="flex flex-col sm:flex-row gap-2">
        <label className="flex-1 min-w-0">
          <span className="sr-only">Second backup folder path</span>
          <input
            type="text"
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setNeedsConfirm(false);
            }}
            placeholder="/media/you/backup-drive/chavanni"
            className="w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[12px]"
          />
        </label>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy || draft.trim() === saved}
            onClick={() => save(draft, false)}
            className="px-3 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[12px] font-semibold disabled:opacity-50"
          >
            Save folder
          </button>
          {needsConfirm && draft.trim() && (
            <button
              type="button"
              disabled={busy}
              onClick={() => save(draft, true)}
              className="px-3 py-1.5 rounded-[6px] border border-[var(--cv-accent)] bg-[var(--cv-surface)] text-[12px] font-semibold text-[var(--cv-accent)]"
            >
              Use this folder for this installation
            </button>
          )}
          {saved && (
            <button
              type="button"
              disabled={busy}
              onClick={() => save("")}
              className="px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px]"
            >
              Clear
            </button>
          )}
        </div>
      </div>
      {message && (
        <div className="rounded-[6px] border border-[var(--cv-gain)]/45 bg-[var(--cv-gain-soft)] px-2.5 py-1.5 text-[12px] text-[var(--cv-gain)]">
          {message}
        </div>
      )}
      {error && (
        <div className="rounded-[6px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-2.5 py-1.5 text-[12px] text-[var(--cv-error)] break-words">
          {error}
        </div>
      )}
      {warning && (
        <div className="rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60 px-2.5 py-1.5 text-[12px] text-[var(--cv-warning)] break-words">
          {warning}
        </div>
      )}
      {status && status.status !== "not_configured" && (
        <div
          className={`rounded-[8px] border p-3 space-y-1.5 ${
            hasProblem
              ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60"
              : "border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[12px] font-semibold break-all">
              {status.configured_path}
            </span>
            {hasProblem ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                <AlertTriangle className="w-3 h-3" />
                <span>{status.status === "unavailable" ? "Unavailable" : "Backup failed"}</span>
              </span>
            ) : status.status === "ok" ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-gain)]/45 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[10.5px] font-semibold whitespace-nowrap">
                <CheckCircle2 className="w-3 h-3" />
                <span>Healthy</span>
              </span>
            ) : (
              <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                {status.status === "old"
                  ? "Last copy is old"
                  : status.status === "failed"
                  ? "Backup failed"
                  : "No copy yet"}
              </span>
            )}
          </div>
          {status.last_good_date ? (
            <div className="text-[12px] text-[var(--cv-ink)]">
              Last good copy there:{" "}
              <span className="font-semibold">{formatDayMonth(status.last_good_date)}</span>
              {status.kind ? ` · ${status.kind}` : ""}
              {status.file ? ` · ${status.file}` : ""}
              {status.age_days !== null && status.age_days !== undefined
                ? ` · ${status.age_days} day${status.age_days === 1 ? "" : "s"} old`
                : ""}
            </div>
          ) : (
            <div className="text-[12px] text-[var(--cv-ink-muted)]">
              No good copy in the second folder yet.
            </div>
          )}
          {status.last_attempt_at && (
            <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
              Last backup attempt: {formatIst(status.last_attempt_at)}
              {status.last_attempt_status ? ` · ${status.last_attempt_status}` : ""}
            </div>
          )}
          {status.same_device && (
            <div className="rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-surface)] px-2.5 py-1.5 text-[11.5px] text-[var(--cv-warning)] leading-relaxed">
              This folder is on the same disk/drive as the data folder, so one disk failure would
              lose both copies. A separate mounted drive is safer.
            </div>
          )}
          {status.error && (
            <div className="rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-surface)] px-2.5 py-1.5 text-[11.5px] text-[var(--cv-warning)] break-words leading-relaxed">
              {status.error}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
