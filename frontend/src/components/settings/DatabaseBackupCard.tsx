import React, { useState } from "react";
import type { components } from "../../api/schema";
import { formatIst } from "../../lib/istDate";
import { Button } from "../ui/Button";
import { CheckIcon, CopyIcon, RefreshIcon, UndoIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type BackupFileDto = components["schemas"]["BackupFileDto"];

export interface DatabaseBackupCardProps {
  summary: SettingsSummaryResponse | null;
  onRunBackup: () => Promise<void>;
}

const KIND_LABELS: Record<string, string> = {
  daily: "Daily",
  monthly: "Monthly",
  "pre-migration": "Before migration",
  "pre-restore": "Before restore",
};

const KIND_NOTES: Record<string, string> = {
  "pre-migration":
    "Written by uv run chavanni migrate or a service starting on an older schema. Restore it with the command shown, then run uv run chavanni migrate again if it is older than the current version.",
  "pre-restore":
    "The database, master key, config and statements as they were before a restore (or the unverified files of a damaged one). Restore this one entry with the command shown to undo that restore, including saved CAS passwords.",
};

export const DatabaseBackupCard: React.FC<DatabaseBackupCardProps> = ({
  summary,
  onRunBackup,
}) => {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copiedPath, setCopiedPath] = useState<string | null>(null);

  const backups: BackupFileDto[] = summary?.backups ?? [];
  const kindsPresent = new Set(backups.map((b) => b.kind));

  const copyCommand = async (command: string) => {
    try {
      await navigator.clipboard.writeText(command);
      setCopiedPath(command);
      setTimeout(() => setCopiedPath((cur) => (cur === command ? null : cur)), 1500);
    } catch {
      setCopiedPath(null);
    }
  };

  return (
    <div className="cv-card p-5 space-y-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-md font-medium">Database &amp; Backups</h2>
        <Button
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError(null);
            setMessage(null);
            try {
              await onRunBackup();
              setMessage("Backup completed and passed its consistency check.");
            } catch (err) {
              setError(err instanceof Error ? err.message : "Backup failed");
            } finally {
              setBusy(false);
            }
          }}
          variant="secondary"
          size="sm"
        >
          <RefreshIcon className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} />
          <span>Run backup now</span>
        </Button>
      </div>
      <div className="space-y-1 text-xs text-ink-muted">
        <div>
          Database file:{" "}
          <span className="font-mono text-ink break-all">{summary?.db_path}</span>
        </div>
        <div>
          Database version {summary?.schema_version} · Size:{" "}
          {summary ? `${(summary.db_size_bytes / 1024).toFixed(1)} KB` : "—"}
        </div>
      </div>
      {message && (
        <div className="rounded-sm border border-gain/45 bg-gain-soft px-2.5 py-1.5 text-xs text-gain">
          {message}
        </div>
      )}
      {error && (
        <div className="rounded-sm border border-error/50 bg-error-soft px-2.5 py-1.5 text-xs text-error break-words">
          {error}
        </div>
      )}
      <ScrollArea label="Database backups" className="max-h-[260px]">
        <table className="cv-ledger-table min-w-[300px]">
          <thead>
            <tr>
              <th>Backup file</th>
              <th>Tier</th>
              <th className="num">Size</th>
            </tr>
          </thead>
          <tbody>
            {backups.length === 0 ? (
              <tr>
                <td colSpan={3} className="text-center py-4 text-ink-muted">
                  No backups created yet. Click &ldquo;Run backup now&rdquo; above.
                </td>
              </tr>
            ) : (
              backups.map((b) => (
                <tr key={`${b.kind}-${b.path ?? b.name}`}>
                  <td className="font-mono text-xs break-all">
                    <div>
                      <span>{b.name}</span>
                      {b.verified === false && (
                        <span className="ml-1.5 text-2xs font-sans font-medium text-warning">
                          unverified
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs font-sans text-ink-muted">
                      <span className="whitespace-nowrap">{formatIst(b.modified_at)}</span>
                      {b.restore_command && (
                        <Button
                          onClick={() => copyCommand(b.restore_command!)}
                          variant="link"
                          size="sm"
                          title={b.restore_command}
                        >
                          {copiedPath === b.restore_command ? (
                            <CheckIcon className="w-3 h-3" />
                          ) : (
                            <CopyIcon className="w-3 h-3" />
                          )}
                          <span>{copiedPath === b.restore_command ? "Copied" : "Copy restore command"}</span>
                        </Button>
                      )}
                    </div>
                  </td>
                  <td className="whitespace-nowrap">{KIND_LABELS[b.kind] ?? b.kind}</td>
                  <td className="num">{(b.size_bytes / 1024).toFixed(1)} KB</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </ScrollArea>
      <div className="space-y-1 text-xs text-ink-muted leading-relaxed">
        <p>
          Restore any copy from a shell after stopping the app:{" "}
          <span className="font-mono text-ink">
            uv run chavanni restore &lt;file&gt;
          </span>
          . In Docker use{" "}
          <span className="font-mono">
            docker compose run --rm web chavanni restore &lt;file&gt;
          </span>
          . Restore saves the current database (and, for a full restore, the old key, config and
          statements) as one pre-restore entry under{" "}
          <span className="font-mono">backups/pre-restore/</span> first and refuses while the
          app or a job is running. Copy a file&apos;s restore command from the table above.
        </p>
        <p className="rounded-sm border border-rule bg-surface-sunken px-2.5 py-2">
          <span className="font-medium text-ink">What each copy leaves out: </span>
          daily, monthly and second-folder copies are database copies only. They do not include
          the master key (so saved CAS passwords do not work from them),{" "}
          <span className="font-mono">config.toml</span> or the raw statements under{" "}
          <span className="font-mono break-all">{summary?.imports_path || "imports/"}</span>
          . Use the complete encrypted backup below to include those.
        </p>
        {[...kindsPresent]
          .filter((k) => KIND_NOTES[k])
          .map((k) => (
            <p key={k}>
              <span className="font-medium text-ink">{KIND_LABELS[k]}: </span>
              {KIND_NOTES[k]}
            </p>
          ))}
        <p>
          Local backups keep 14 daily and 12 monthly copies. Pre-migration and pre-restore copies are
          never pruned automatically, and pre-restore folders are listed as one entry that restores
          the database, master key, config and statements together.
        </p>
        <div className="rounded-sm border border-rule bg-surface-sunken p-2.5 space-y-1">
          <div className="font-medium text-ink">Raw statements</div>
          <p>
            Stored unencrypted (owner-only permissions) under{" "}
            <span className="font-mono text-ink break-all">
              {summary?.imports_path || "imports/"}
            </span>
            : {summary?.raw_statements_count ?? 0} file
            {summary?.raw_statements_count === 1 ? "" : "s"},{" "}
            {summary?.raw_statements_size_bytes
              ? `${(summary.raw_statements_size_bytes / 1024).toFixed(1)} KB`
              : "0 KB"}
            . They are kept until you delete them and are never expired or removed automatically;
            the encrypted full backup below includes them.
          </p>
        </div>
        <div className="flex items-start gap-1.5">
          <UndoIcon className="w-3 h-3 shrink-0 mt-0.5" />
          <span>
            An import made from a ledger export does not need its original statement file; undo
            history is kept inside the export archive.
          </span>
        </div>
      </div>
    </div>
  );
};
