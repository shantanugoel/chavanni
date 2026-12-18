import { AlertTriangle, RefreshCw } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { formatDayMonth, formatIst } from "../../lib/istDate";

type DataHealthBackupDto = components["schemas"]["DataHealthBackupDto"];

export interface BackupHealthSectionProps {
  backup: DataHealthBackupDto;
  privacy: boolean;
  backupLink: string;
  onNavigate: (path: string) => void;
  maskText: (text: string | null | undefined, privacy: boolean) => string;
  runStatusLabel: (status: string | null | undefined) => string;
  LinkButton: React.FC<{ path: string; label: string; onNavigate: (path: string) => void }>;
}

export const BackupHealthSection: React.FC<BackupHealthSectionProps> = ({
  backup,
  privacy,
  backupLink,
  onNavigate,
  maskText,
  runStatusLabel,
  LinkButton,
}) => {
  const damaged = backup.damaged_files ?? [];
  const second = backup.second;
  return (
    <section className="cv-card p-4 sm:p-5 space-y-3">
      <h2 className="text-[15px] font-semibold text-[var(--cv-ink)]">Last good backup</h2>
      <div className="rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)] px-2.5 py-2 text-[11.5px] text-[var(--cv-ink-muted)] leading-relaxed">
        Daily, monthly and second-folder copies are database copies only: they leave out the master
        key (saved CAS passwords), <span className="font-mono-code">config.toml</span> and the raw
        statements. Use an encrypted full backup in Settings to include them.
      </div>
      {backup.last_good_date ? (
        <div
          className={`rounded-[8px] border p-3.5 space-y-1 ${
            backup.stale
              ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60"
              : "border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-[15px] font-semibold text-[var(--cv-ink)]">
              {formatDayMonth(backup.last_good_date)}
            </div>
            {backup.stale && (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                <AlertTriangle className="w-3 h-3" />
                <span>Old</span>
              </span>
            )}
          </div>
          {backup.stale && backup.limit_days !== null && backup.age_days !== null && (
            <div className="text-[11.5px] text-[var(--cv-warning)]">
              {backup.age_days} days old; the limit is {backup.limit_days} days.
            </div>
          )}
          <div className="text-[11.5px] text-[var(--cv-ink-muted)] break-words">
            {backup.kind ? `${backup.kind} · ` : ""}
            {backup.file}
          </div>
        </div>
      ) : (
        <div className="rounded-[8px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60 p-3.5 space-y-2 text-[12px] text-[var(--cv-ink)]">
          <div className="flex items-start gap-2">
            <AlertTriangle className="w-3.5 h-3.5 text-[var(--cv-warning)] shrink-0 mt-0.5" />
            <span>No good backup yet. Run one in Settings so the database can be restored.</span>
          </div>
          <LinkButton path={backupLink} label="Open backup settings" onNavigate={onNavigate} />
        </div>
      )}
      {damaged.length > 0 && (
        <div className="rounded-[8px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-3 py-2 text-[11.5px] text-[var(--cv-error)] leading-relaxed break-words">
          <span className="font-semibold">Damaged backup files skipped: </span>
          {damaged.map((f) => f.name).join(", ")}
        </div>
      )}
      {second && second.status !== "not_configured" && second.configured_path && (
        <div
          className={`rounded-[8px] border p-3.5 space-y-1 ${
            second.status === "failed" || second.status === "unavailable"
              ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60"
              : "border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]"
          }`}
        >
          <div className="text-[12px] font-semibold text-[var(--cv-ink)] break-all">
            Second folder: {second.configured_path}
          </div>
          {second.last_good_date ? (
            <div className="text-[11.5px] text-[var(--cv-ink-muted)] break-words">
              Last good copy there: {formatDayMonth(second.last_good_date)}
              {second.kind ? ` · ${second.kind}` : ""}
              {second.file ? ` · ${second.file}` : ""}
              {second.age_days !== null && second.age_days !== undefined
                ? ` · ${second.age_days} day${second.age_days === 1 ? "" : "s"} old`
                : ""}
              {second.stale ? " (old)" : ""}
            </div>
          ) : (
            <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
              No good copy in the second folder yet.
            </div>
          )}
          {second.same_device && (
            <div className="text-[11.5px] text-[var(--cv-warning)] leading-relaxed">
              This folder is on the same disk/drive as the data folder, so one disk failure would
              lose both copies.
            </div>
          )}
          {second.error && (
            <div className="text-[11.5px] text-[var(--cv-warning)] break-words leading-relaxed">
              {maskText(second.error, privacy)}
            </div>
          )}
          {(second.status === "failed" || second.status === "unavailable") && (
            <LinkButton path={backupLink} label="Fix in Settings" onNavigate={onNavigate} />
          )}
        </div>
      )}
      {(backup.last_run_status || backup.last_run_at) && (
        <div className="text-[12px] text-[var(--cv-ink)] space-y-1">
          <div>
            <span className="text-[var(--cv-ink-muted)]">Last backup run: </span>
            <span
              className={
                backup.last_run_status === "failed" ? "font-semibold text-[var(--cv-error)]" : ""
              }
            >
              {runStatusLabel(backup.last_run_status)}
            </span>
            {backup.last_run_at && (
              <span className="text-[var(--cv-ink-muted)]"> · {formatIst(backup.last_run_at)}</span>
            )}
          </div>
          {backup.last_error && (
            <div className="rounded-[6px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--cv-error)] break-words leading-relaxed">
              {maskText(backup.last_error, privacy)}
            </div>
          )}
        </div>
      )}
      <div className="flex items-center gap-1.5 text-[11.5px] text-[var(--cv-ink-muted)]">
        <RefreshCw className="w-3 h-3" />
        <span>Backups are checked with the same restore check before they are shown.</span>
      </div>
    </section>
  );
};
