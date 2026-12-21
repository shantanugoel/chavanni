import React, { useState } from "react";
import type { components } from "../../api/schema";
import { dataModeHeaders } from "../../lib/api";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";
import { DownloadIcon, LockIcon, ShieldCheckIcon } from "../ui/icons";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];

export interface FullBackupCardProps {
  summary: SettingsSummaryResponse | null;
}

const MIN_PASSPHRASE = 12;

export const FullBackupCard: React.FC<FullBackupCardProps> = ({ summary }) => {
  const [passphrase, setPassphrase] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const download = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    setMessage(null);
    if (passphrase.length < MIN_PASSPHRASE) {
      setError(`The passphrase must be at least ${MIN_PASSPHRASE} characters long.`);
      return;
    }
    if (passphrase !== confirm) {
      setError("The passphrases did not match.");
      return;
    }
    setBusy(true);
    try {
      const res = await fetch("/api/backup/full", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...dataModeHeaders() },
        body: JSON.stringify({ passphrase }),
      });
      if (!res.ok) {
        let detail = `Backup failed (${res.status})`;
        try {
          const body = await res.json();
          if (body?.detail) detail = String(body.detail);
        } catch {
          // ignore
        }
        throw new Error(detail);
      }
      const blob = await res.blob();
      const filename =
        res.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] ||
        "chavanni-full.chavanni-backup";
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setPassphrase("");
      setConfirm("");
      setMessage("Encrypted full backup downloaded. Keep its passphrase somewhere safe.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backup failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="cv-card p-5 space-y-3 text-sm">
      <div className="space-y-1">
        <h2 className="text-md font-medium flex items-center gap-1.5">
          <LockIcon className="w-4 h-4 text-accent" />
          <span>Complete encrypted backup</span>
        </h2>
        <p className="max-w-prose text-xs text-ink-muted leading-relaxed">
          One passphrase-protected file with a consistent copy of the database made while the app
          keeps running, the master key, <span className="font-mono">config.toml</span>{" "}
          and the raw statements in{" "}
          <span className="font-mono break-all">
            {summary?.imports_path || "imports/"}
          </span>
          . The passphrase is only used for this download, never stored or logged, and must be at
          least {MIN_PASSPHRASE} characters. Keep the file and passphrase apart.
        </p>
      </div>
      <form aria-label="Complete encrypted backup" onSubmit={download} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block">
          <span className="text-xs text-ink-muted">Passphrase</span>
          <Input
            type="password"
            value={passphrase}
            autoComplete="new-password"
            onChange={(e) => setPassphrase(e.target.value)}
            fieldSize="md"
            className="mt-1 w-full"
          />
        </label>
        <label className="block">
          <span className="text-xs text-ink-muted">Confirm passphrase</span>
          <Input
            type="password"
            value={confirm}
            autoComplete="new-password"
            onChange={(e) => setConfirm(e.target.value)}
            fieldSize="md"
            className="mt-1 w-full"
          />
        </label>
        <div className="sm:col-span-2 flex flex-wrap items-center gap-2">
          <Button
            type="submit"
            disabled={busy}
            variant="primary"
            size="md"
          >
            <DownloadIcon className="w-3.5 h-3.5" />
            <span>{busy ? "Encrypting…" : "Download encrypted full backup"}</span>
          </Button>
          <span className="text-xs text-ink-muted">
            Same on the command line:{" "}
            <span className="font-mono">uv run chavanni backup-encrypted &lt;file&gt;</span>
          </span>
        </div>
      </form>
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
      <div className="rounded-sm border border-rule bg-surface-sunken p-2.5 space-y-1 text-xs text-ink-muted leading-relaxed">
        <div className="flex items-start gap-1.5 text-ink font-medium">
          <ShieldCheckIcon className="w-3.5 h-3.5 shrink-0 mt-0.5" />
          <span>Restoring on a new machine</span>
        </div>
        <p>
          Install Chavanni, then run{" "}
          <span className="font-mono text-ink">
            uv run chavanni restore &lt;file&gt;
          </span>{" "}
          and enter the passphrase. In Docker:{" "}
          <span className="font-mono text-ink">
            docker compose run --rm -it web chavanni restore /data/&lt;file&gt;
          </span>
          . It asks for nothing else from the old machine; saved CAS passwords work again because
          the master key is restored. If data already exists there it refuses unless you add{" "}
          <span className="font-mono">--yes</span>, and then saves the old database, key, config
          and statements as one pre-restore entry first.
        </p>
        <p className="max-w-[48ch]">
          Passkeys depend on the address the app runs at (its domain name or localhost). On the same
          address they work as before. If the address changed, use the recovery key under Security
          &amp; Secrets, or from a shell on the host run{" "}
          <span className="font-mono text-ink">
            uv run chavanni auth create-session
          </span>{" "}
          and register a new passkey; old passkeys for the old address stay unusable.
        </p>
      </div>
    </div>
  );
};
