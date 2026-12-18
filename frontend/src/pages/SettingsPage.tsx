import {
  Check,
  Clock,
  Copy,
  Database,
  KeyRound,
  Lock,
  Network,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  Users,
} from "lucide-react";
import React, { useEffect, useState } from "react";
import type { components } from "../api/schema";
import { PanText } from "../components/common/PanText";
import { RecoveryKeyNotice } from "../components/common/RecoveryKeyNotice";
import { ToggleSwitch } from "../components/common/ToggleSwitch";
import { CRON_PRESETS } from "../lib/cron";
import { formatDayMonth, formatIst, formatIstDate } from "../lib/istDate";
import { maskPan, maskPanText } from "../lib/pan";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type McpTokenDto = components["schemas"]["McpTokenDto"];
type McpTokenCreatedResponse = components["schemas"]["McpTokenCreatedResponse"];
type PasskeyDto = components["schemas"]["PasskeyDto"];
type SessionDto = components["schemas"]["SessionDto"];
type RecoveryKeyStatusDto = components["schemas"]["RecoveryKeyStatusDto"];
type RecoveryKeyCreatedResponse = components["schemas"]["RecoveryKeyCreatedResponse"];
type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];

export interface SettingsPageProps {
  summary: SettingsSummaryResponse | null;
  mcpTokens: McpTokenDto[];
  passkeys: PasskeyDto[];
  sessions: SessionDto[];
  recoveryKeyStatus: RecoveryKeyStatusDto | null;
  secretNames: string[];
  pans: PanDto[];
  accounts: AccountDto[];
  /** Privacy mode: PANs stay masked and cannot be revealed. */
  privacy: boolean;
  /** Open a specific tab when arriving from a Data Health fix link. */
  initialSubTab?: "family" | "system" | "security" | "mcp";
  onUpdatePreferences: (prefs: Record<string, string>) => Promise<void>;
  /** `expiresInDays` null = never expires; `panIds` null = every PAN. */
  onCreateMcpToken: (
    label: string,
    expiresInDays: number | null,
    panIds: string[] | null
  ) => Promise<McpTokenCreatedResponse>;
  onRevokeMcpToken: (id: number) => Promise<void>;
  onUpsertPan: (pan: string, label: string, isPrimary: boolean) => Promise<void>;
  onReassignAccountPan: (accountId: number, ownerPan: string) => Promise<void>;
  /** Resolves to how many other sessions were signed out with the passkey. */
  onDeletePasskey: (id: number) => Promise<number>;
  onSignOutSession: (id: number) => Promise<void>;
  /** Resolves to how many sessions were signed out. */
  onSignOutOtherSessions: () => Promise<number>;
  onCreateRecoveryKey: () => Promise<RecoveryKeyCreatedResponse>;
  onSaveSecret: (name: string, value: string) => Promise<void>;
  onDeleteSecret: (name: string) => Promise<void>;
  onUpdateSchedule: (jobName: string, enabled: boolean, cron: string) => Promise<void>;
  onRunJob: (jobName: string) => Promise<void>;
  onRestoreIgnoredInstrument: (instrumentId: number) => Promise<void>;
  onRunBackup: () => Promise<void>;
  onResetNotes: () => Promise<void>;
  onRefresh: () => Promise<void>;
}

function bufferToBase64url(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let str = "";
  for (let i = 0; i < bytes.byteLength; i++) {
    str += String.fromCharCode(bytes[i]);
  }
  return btoa(str).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function base64urlToBuffer(b64u: string): ArrayBuffer {
  const pad = b64u.length % 4 === 0 ? "" : "=".repeat(4 - (b64u.length % 4));
  const b64 = b64u.replace(/-/g, "+").replace(/_/g, "/") + pad;
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes.buffer;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({
  privacy,
  initialSubTab,
  summary,
  mcpTokens,
  passkeys,
  sessions,
  recoveryKeyStatus,
  secretNames,
  pans,
  accounts,
  onUpdatePreferences,
  onCreateMcpToken,
  onRevokeMcpToken,
  onUpsertPan,
  onReassignAccountPan,
  onDeletePasskey,
  onSignOutSession,
  onSignOutOtherSessions,
  onCreateRecoveryKey,
  onSaveSecret,
  onDeleteSecret,
  onUpdateSchedule,
  onRunJob,
  onRestoreIgnoredInstrument,
  onRunBackup,
  onResetNotes,
  onRefresh,
}) => {
  const [subTab, setSubTab] = useState<"family" | "system" | "security" | "mcp">(
    initialSubTab ?? "family"
  );
  const [tokenLabel, setTokenLabel] = useState("Remote Claude / Cursor");
  const [createdToken, setCreatedToken] = useState<McpTokenCreatedResponse | null>(null);
  // "" = never expires; otherwise a number of days. New tokens expire after 90 days unless changed.
  const [tokenExpiry, setTokenExpiry] = useState("90");
  // Empty = every PAN; otherwise the opaque ids of the PANs the token may read.
  const [tokenPanIds, setTokenPanIds] = useState<string[]>([]);
  const [newRecoveryKey, setNewRecoveryKey] = useState<RecoveryKeyCreatedResponse | null>(null);
  const [issuedPasskeyRecoveryKey, setIssuedPasskeyRecoveryKey] = useState<string | null>(null);
  const [confirmRecoveryKey, setConfirmRecoveryKey] = useState(false);
  const [confirmSignOutOthers, setConfirmSignOutOthers] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [copyFailedKey, setCopyFailedKey] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  // Confirmations
  const [confirmRevokeId, setConfirmRevokeId] = useState<number | null>(null);
  const [confirmPasskeyId, setConfirmPasskeyId] = useState<number | null>(null);
  const [confirmSecretName, setConfirmSecretName] = useState<string | null>(null);

  // Family PAN form
  const [panForm, setPanForm] = useState({ pan: "", label: "", isPrimary: false });
  const [acctPanDraft, setAcctPanDraft] = useState<Record<number, string>>({});

  // Security / Secret form
  const [passkeyLabel, setPasskeyLabel] = useState("Workstation Passkey");
  const [secretName, setSecretName] = useState("cas_password_primary");
  const [secretVal, setSecretVal] = useState("");

  // System preferences & scheduler draft
  const [prefDraft, setPrefDraft] = useState<Record<string, string>>({});
  const [cronDraft, setCronDraft] = useState<Record<string, string>>({});
  const [schedBusyJob, setSchedBusyJob] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (initialSubTab) setSubTab(initialSubTab);
  }, [initialSubTab]);

  useEffect(() => {
    if (summary?.preferences) {
      setPrefDraft(summary.preferences);
    }
    if (summary?.scheduled_jobs) {
      const nextCron: Record<string, string> = {};
      for (const j of summary.scheduled_jobs) {
        nextCron[j.job_name] = j.cron;
      }
      setCronDraft(nextCron);
    }
  }, [summary]);

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setCopyFailedKey(null);
      setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1500);
    } catch {
      // Clipboard may be unavailable on plain HTTP; show a hint to copy by hand.
      setCopiedKey(null);
      setCopyFailedKey(key);
    }
  };

  const handleRegisterExtraPasskey = async () => {
    setBusy(true);
    setErrMsg(null);
    setStatusMsg(null);
    try {
      const optRes = await fetch("/api/auth/register/options", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label: passkeyLabel || "Passkey" }),
      });
      if (!optRes.ok)
        throw new Error((await optRes.json()).detail || "Failed to start passkey registration");
      const { challenge_id, options } = await optRes.json();
      const publicKey: PublicKeyCredentialCreationOptions = {
        ...options,
        challenge: base64urlToBuffer(options.challenge),
        user: { ...options.user, id: base64urlToBuffer(options.user.id) },
        excludeCredentials: (options.excludeCredentials || []).map(
          (c: { id: string; type: PublicKeyCredentialType }) => ({
            ...c,
            id: base64urlToBuffer(c.id),
          })
        ),
      };
      const cred = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential | null;
      if (!cred) throw new Error("Passkey creation cancelled.");
      const resp = cred.response as AuthenticatorAttestationResponse;
      const verRes = await fetch("/api/auth/register/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          challenge_id,
          label: passkeyLabel || "Passkey",
          credential: {
            id: cred.id,
            rawId: bufferToBase64url(cred.rawId),
            type: cred.type,
            response: {
              attestationObject: bufferToBase64url(resp.attestationObject),
              clientDataJSON: bufferToBase64url(resp.clientDataJSON),
            },
          },
        }),
      });
      if (!verRes.ok) {
        let detail = "Passkey registration failed";
        try {
          const body = await verRes.json();
          if (body && typeof body.detail === "string" && body.detail) detail = body.detail;
        } catch {
          // Non-JSON error response (e.g. proxy error page)
        }
        throw new Error(detail);
      }
      let recoveryKey: string | null = null;
      try {
        const data = (await verRes.json()) as { recovery_key?: unknown };
        if (typeof data?.recovery_key === "string" && data.recovery_key) {
          recoveryKey = data.recovery_key;
        }
      } catch {
        // An empty or non-JSON success body means no recovery key was issued.
      }
      if (recoveryKey) {
        setNewRecoveryKey(null);
        setIssuedPasskeyRecoveryKey(recoveryKey);
        setStatusMsg(null);
      } else {
        setIssuedPasskeyRecoveryKey(null);
        setStatusMsg("New passkey registered.");
      }
      await onRefresh();
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "Passkey error");
    } finally {
      setBusy(false);
    }
  };

  const httpConfigSnippet = JSON.stringify(
    {
      mcpServers: {
        chavanni: {
          type: "http",
          url: summary?.mcp_http_url || "https://chavanni.home.example.com/mcp",
          headers: {
            Authorization: `Bearer ${createdToken?.token || "<PASTE_CHV_TOKEN>"}`,
          },
        },
      },
    },
    null,
    2
  );

  const stdioConfigSnippet = JSON.stringify(
    {
      mcpServers: {
        chavanni: {
          command: "uv",
          args: [
            "run",
            "--directory",
            summary?.mcp_stdio_command.split("--directory ")[1]?.split(" chavanni")[0] ||
              "/path/to/chavanni",
            "chavanni",
            "mcp",
          ],
        },
      },
    },
    null,
    2
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[20px] font-semibold tracking-tight">Settings</h1>
          <p className="text-[13px] text-[var(--cv-ink-muted)]">
            Manage family PANs, automated sync schedules, passkeys, encrypted CAS passwords, and
            AI MCP access.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1 border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface-raised)] p-1 shadow-[var(--cv-shadow-card)]">
          {(
            [
              ["family", "Family & PANs", Users],
              ["system", "Sync & Backups", Database],
              ["security", "Security & Secrets", Lock],
              ["mcp", "MCP & AI Agents", Network],
            ] as const
          ).map(([id, lbl, Icon]) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setSubTab(id);
                setErrMsg(null);
                setStatusMsg(null);
                setConfirmRevokeId(null);
                setConfirmPasskeyId(null);
                setConfirmSecretName(null);
                setCopiedKey(null);
                setCopyFailedKey(null);
              }}
              className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
                subTab === id
                  ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                  : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              <span>{lbl}</span>
            </button>
          ))}
        </div>
      </div>

      {statusMsg && (
        <div className="p-2.5 rounded-[6px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[13px] font-semibold">
          {statusMsg}
        </div>
      )}
      {errMsg && (
        <div className="p-2.5 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]">
          {errMsg}
        </div>
      )}

      {/* 1. Family & PANs */}
      {subTab === "family" && (
        <div className="space-y-5">
          <div className="cv-card p-5 space-y-3">
            <h2 className="text-[15px] font-semibold">Add or rename family PAN</h2>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setErrMsg(null);
                try {
                  await onUpsertPan(panForm.pan, panForm.label, panForm.isPrimary);
                  setPanForm({ pan: "", label: "", isPrimary: false });
                  setStatusMsg("Family PAN saved.");
                } catch (err) {
                  setErrMsg(err instanceof Error ? err.message : "Failed to save PAN");
                }
              }}
              className="grid grid-cols-1 sm:grid-cols-4 gap-2.5 items-end"
            >
              <label className="block">
                <span className="text-[12px] text-[var(--cv-ink-muted)]">PAN (10 chars)</span>
                <input
                  required
                  maxLength={10}
                  value={panForm.pan}
                  onChange={(e) => setPanForm({ ...panForm, pan: e.target.value.toUpperCase() })}
                  placeholder="ABCDE1234F"
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[13px]"
                />
              </label>
              <label className="block sm:col-span-2">
                <span className="text-[12px] text-[var(--cv-ink-muted)]">Member label</span>
                <input
                  required
                  value={panForm.label}
                  onChange={(e) => setPanForm({ ...panForm, label: e.target.value })}
                  placeholder="e.g. Aarav (Primary)"
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
                />
              </label>
              <div className="flex items-center gap-3">
                <label className="inline-flex items-center gap-1.5 text-[12px]">
                  <input
                    type="checkbox"
                    checked={panForm.isPrimary}
                    onChange={(e) => setPanForm({ ...panForm, isPrimary: e.target.checked })}
                  />
                  <span>Primary</span>
                </label>
                <button
                  type="submit"
                  className="px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
                >
                  Save PAN
                </button>
              </div>
            </form>

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>PAN</th>
                    <th>Label</th>
                    <th>Role</th>
                  </tr>
                </thead>
                <tbody>
                  {pans.map((p) => (
                    <tr key={p.pan_id}>
                      <td className="font-semibold">
                        <PanText pan={p.pan} privacy={privacy} />
                      </td>
                      <td>{maskPanText(p.label)}</td>
                      <td>
                        {p.is_primary ? (
                          <span className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold">
                            Primary
                          </span>
                        ) : (
                          "Member"
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3">
            <h2 className="text-[15px] font-semibold">Accounts &amp; Folios PAN Routing</h2>
            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Kind</th>
                    <th>Institution</th>
                    <th>Account / Folio</th>
                    <th>Owner PAN</th>
                    <th>Reassign</th>
                  </tr>
                </thead>
                <tbody>
                  {accounts.map((a) => (
                    <tr key={a.id}>
                      <td>{a.kind}</td>
                      <td className="font-semibold">{a.institution}</td>
                      <td className="font-mono-code text-[12px]">{a.external_id}</td>
                      <td className="text-[12px]">
                        <PanText pan={a.owner_pan} privacy={privacy} empty="Unassigned" />
                      </td>
                      <td>
                        <div className="flex items-center gap-1.5">
                          <select
                            value={acctPanDraft[a.id] ?? a.owner_pan ?? ""}
                            onChange={(e) =>
                              setAcctPanDraft({ ...acctPanDraft, [a.id]: e.target.value })
                            }
                            className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[12px]"
                          >
                            <option value="">Select PAN…</option>
                            {pans.map((p) => (
                              <option key={p.pan_id} value={p.pan}>
                                {maskPan(p.pan)} ({maskPanText(p.label)})
                              </option>
                            ))}
                          </select>
                          <button
                            type="button"
                            onClick={async () => {
                              const target = acctPanDraft[a.id] ?? a.owner_pan;
                              if (!target) return;
                              setErrMsg(null);
                              try {
                                await onReassignAccountPan(a.id, target);
                                setStatusMsg(
                                  `Updated PAN for ${a.institution} · ${a.external_id}.`
                                );
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error ? err.message : "Failed to reassign PAN"
                                );
                              }
                            }}
                            className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                          >
                            Apply
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 2. Sync & Backups */}
      {subTab === "system" && (
        <div className="space-y-4">
          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-[15px] font-semibold flex items-center gap-2">
                  <Clock className="w-4 h-4 text-[var(--cv-accent)]" />
                  <span>Scheduled Sync &amp; Backup Jobs (IST)</span>
                </h2>
                <p className="text-[12px] text-[var(--cv-ink-muted)] mt-0.5">
                  Toggle automated jobs or customize their 5-field cron schedules (Asia/Kolkata).
                  Changes apply live to <span className="font-mono-code">chavanni scheduler</span>{" "}
                  (Docker or systemd) with no restart. A run missed while it was stopped is made up
                  once when it starts again.
                </p>
              </div>
            </div>

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table min-w-[760px]">
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Enabled</th>
                    <th>Schedule (IST cron)</th>
                    <th>Next run (IST)</th>
                    <th>Last run</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {(summary?.scheduled_jobs || []).map((job) => {
                    const draft = cronDraft[job.job_name] ?? job.cron;
                    const dirty = draft.trim() !== job.cron;
                    const presetValue = CRON_PRESETS.some((p) => p.value === draft.trim())
                      ? draft.trim()
                      : "__custom__";
                    const isBusy = schedBusyJob === job.job_name;
                    return (
                      <tr key={job.job_name}>
                        <td>
                          <div className="font-semibold text-[13px]">{job.label}</div>
                          <div className="text-[11px] text-[var(--cv-ink-muted)]">
                            {job.description}
                          </div>
                        </td>
                        <td>
                          <ToggleSwitch
                            checked={job.enabled}
                            disabled={isBusy}
                            ariaLabel={`Toggle ${job.label}`}
                            label={job.enabled ? "On" : "Paused"}
                            onChange={async (next) => {
                              setSchedBusyJob(job.job_name);
                              setErrMsg(null);
                              setStatusMsg(null);
                              try {
                                await onUpdateSchedule(job.job_name, next, job.cron);
                                setStatusMsg(
                                  `${job.label} ${next ? "enabled" : "paused"}.`
                                );
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error ? err.message : "Failed to update schedule"
                                );
                              } finally {
                                setSchedBusyJob(null);
                              }
                            }}
                          />
                        </td>
                        <td>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <select
                              aria-label={`Preset schedule for ${job.label}`}
                              value={presetValue}
                              onChange={(e) => {
                                if (e.target.value !== "__custom__") {
                                  setCronDraft({ ...cronDraft, [job.job_name]: e.target.value });
                                }
                              }}
                              className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px]"
                            >
                              {CRON_PRESETS.map((p) => (
                                <option key={p.value} value={p.value}>
                                  {p.label}
                                </option>
                              ))}
                              <option value="__custom__">Custom cron</option>
                            </select>
                            <input
                              type="text"
                              aria-label={`Cron expression for ${job.label}`}
                              value={draft}
                              onChange={(e) =>
                                setCronDraft({ ...cronDraft, [job.job_name]: e.target.value })
                              }
                              className="w-32 px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[12px]"
                            />
                            {dirty && (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={async () => {
                                  setSchedBusyJob(job.job_name);
                                  setErrMsg(null);
                                  setStatusMsg(null);
                                  try {
                                    await onUpdateSchedule(job.job_name, job.enabled, draft);
                                    setStatusMsg(`Saved schedule for ${job.label}.`);
                                  } catch (err) {
                                    setErrMsg(
                                      err instanceof Error
                                        ? err.message
                                        : "Invalid cron expression"
                                    );
                                  } finally {
                                    setSchedBusyJob(null);
                                  }
                                }}
                                className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] text-[12px] font-semibold disabled:opacity-50"
                              >
                                Save
                              </button>
                            )}
                          </div>
                        </td>
                        <td className="font-mono-code text-[12px] text-[var(--cv-ink-muted)] whitespace-nowrap">
                          {job.enabled && job.next_run_at
                            ? formatIst(job.next_run_at)
                            : "Paused"}
                        </td>
                        <td>
                          {job.last_status ? (
                            <div className="space-y-0.5">
                              <span
                                className={`inline-block px-1.5 py-0.5 text-[11px] font-semibold rounded-[4px] border ${
                                  job.last_status === "ok"
                                    ? "border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                                    : job.last_status === "failed"
                                    ? "border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)]"
                                    : "border-[var(--cv-rule)]"
                                }`}
                              >
                                {job.last_status}
                              </span>
                              {job.last_started_at && (
                                <div className="font-mono-code text-[10px] text-[var(--cv-ink-muted)]">
                                  {formatIst(job.last_started_at)}
                                </div>
                              )}
                              {job.last_data_date && (
                                <div className="text-[10px] text-[var(--cv-ink-muted)]">
                                  Data as of {formatDayMonth(job.last_data_date)}
                                </div>
                              )}
                              {job.last_error && (
                                <div
                                  title={job.last_error}
                                  className="text-[10px] text-[var(--cv-error)] max-w-[180px] truncate"
                                >
                                  {job.last_error}
                                </div>
                              )}
                            </div>
                          ) : (
                            <span className="text-[12px] text-[var(--cv-ink-muted)]">Never</span>
                          )}
                        </td>
                        <td>
                          <button
                            type="button"
                            disabled={schedBusyJob !== null}
                            onClick={async () => {
                              setSchedBusyJob(job.job_name);
                              setErrMsg(null);
                              setStatusMsg(null);
                              try {
                                await onRunJob(job.job_name);
                                setStatusMsg(`Completed ${job.label}.`);
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error ? err.message : `${job.label} failed`
                                );
                              } finally {
                                setSchedBusyJob(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px] font-semibold hover:border-[var(--cv-accent)] disabled:opacity-50 whitespace-nowrap"
                          >
                            <Play className="w-3 h-3" />
                            <span>{isBusy ? "Working…" : "Run now"}</span>
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1 max-w-2xl">
                <h2 className="text-[15px] font-semibold">Per-holding price lookups</h2>
                <p className="text-[12.5px] text-[var(--cv-ink-muted)] leading-relaxed">
                  Most feeds download files that are the same for everyone (AMFI NAVs, NSE
                  bhavcopy, index lists, mutual-fund archives), so those servers learn nothing
                  about what you hold. Two history backfills ask about one holding at a time:{" "}
                  <strong>mfapi.in</strong> receives each held fund&apos;s scheme code and{" "}
                  <strong>Yahoo Finance</strong> receives each held stock, ETF or SGB ticker. Turn
                  this off and neither is asked; fund history then comes from the bulk archive
                  only, and stock history fills from daily bhavcopies from now on.
                </p>
              </div>
              <ToggleSwitch
                checked={(summary?.preferences?.per_holding_lookups_enabled ?? "true") !== "false"}
                label={
                  (summary?.preferences?.per_holding_lookups_enabled ?? "true") !== "false"
                    ? "On"
                    : "Off"
                }
                ariaLabel="Per-holding price lookups"
                onChange={async (next) => {
                  setErrMsg(null);
                  try {
                    await onUpdatePreferences({
                      per_holding_lookups_enabled: next ? "true" : "false",
                    });
                    setStatusMsg(
                      next
                        ? "Per-holding lookups turned on."
                        : "Per-holding lookups turned off. No request will name a holding."
                    );
                  } catch (err) {
                    setErrMsg(err instanceof Error ? err.message : "Failed to save setting");
                  }
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="cv-card p-5 space-y-3">
              <h2 className="text-[15px] font-semibold">Freshness &amp; Staleness Thresholds (Days)</h2>
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  setErrMsg(null);
                  try {
                    await onUpdatePreferences({
                      staleness_cas_days: prefDraft.staleness_cas_days || "35",
                      staleness_broker_days: prefDraft.staleness_broker_days || "35",
                      staleness_nav_days: prefDraft.staleness_nav_days || "3",
                      staleness_bhavcopy_days: prefDraft.staleness_bhavcopy_days || "4",
                    });
                    setStatusMsg("Staleness thresholds updated.");
                  } catch (err) {
                    setErrMsg(err instanceof Error ? err.message : "Failed to save thresholds");
                  }
                }}
                className="grid grid-cols-2 gap-3 text-[13px]"
              >
                {(
                  [
                    ["staleness_cas_days", "CAS statements (days)"],
                    ["staleness_broker_days", "Zerodha / DPC9 (days)"],
                    ["staleness_nav_days", "AMFI NAV feed (days)"],
                    ["staleness_bhavcopy_days", "NSE Bhavcopy (days)"],
                  ] as const
                ).map(([k, lbl]) => (
                  <label key={k} className="block">
                    <span className="text-[12px] text-[var(--cv-ink-muted)]">{lbl}</span>
                    <input
                      type="number"
                      min={1}
                      max={3650}
                      value={prefDraft[k] ?? "35"}
                      onChange={(e) => setPrefDraft({ ...prefDraft, [k]: e.target.value })}
                      className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
                    />
                  </label>
                ))}
                <div className="col-span-2 flex flex-wrap items-center gap-2">
                  <button
                    type="submit"
                    className="px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
                  >
                    Save thresholds
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      setErrMsg(null);
                      try {
                        await onResetNotes();
                        setStatusMsg("Dismissed/snoozed margin notes restored.");
                      } catch (err) {
                        setErrMsg(err instanceof Error ? err.message : "Failed to restore notes");
                      }
                    }}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px]"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    <span>Restore margin notes ({summary?.dismissed_notes_count || 0})</span>
                  </button>
                </div>
              </form>
            </div>

            <div className="cv-card p-5 space-y-3 text-[13px]">
              <div className="flex items-center justify-between">
                <h2 className="text-[15px] font-semibold">Database &amp; Backups</h2>
                <button
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setErrMsg(null);
                    try {
                      await onRunBackup();
                      setStatusMsg("SQLite backup completed and passed integrity_check.");
                    } catch (err) {
                      setErrMsg(err instanceof Error ? err.message : "Backup failed");
                    } finally {
                      setBusy(false);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} />
                  <span>Run backup now</span>
                </button>
              </div>
              <div className="space-y-1 text-[12px] text-[var(--cv-ink-muted)]">
                <div>
                  DB path:{" "}
                  <span className="font-mono-code text-[var(--cv-ink)]">{summary?.db_path}</span>
                </div>
                <div>
                  Schema v{summary?.schema_version} · Journal:{" "}
                  <span className="font-mono-code uppercase">{summary?.journal_mode}</span> · Size:{" "}
                  {summary ? `${(summary.db_size_bytes / 1024).toFixed(1)} KB` : "—"}
                </div>
              </div>
              <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto max-h-[180px]">
                <table className="cv-ledger-table">
                  <thead>
                    <tr>
                      <th>Backup file</th>
                      <th>Tier</th>
                      <th className="num">Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {!summary?.backups.length ? (
                      <tr>
                        <td colSpan={3} className="text-center py-4 text-[var(--cv-ink-muted)]">
                          No backups created yet. Click &ldquo;Run backup now&rdquo; above.
                        </td>
                      </tr>
                    ) : (
                      summary.backups.map((b) => (
                        <tr key={`${b.kind}-${b.name}`}>
                          <td className="font-mono-code text-[12px]">{b.name}</td>
                          <td>{b.kind}</td>
                          <td className="num">{(b.size_bytes / 1024).toFixed(1)} KB</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3">
            <div>
              <h2 className="text-[15px] font-semibold">
                Ignored Instruments (Skipped on Future Imports)
              </h2>
              <p className="text-[12px] text-[var(--cv-ink-muted)] mt-0.5">
                Holdings removed with &ldquo;Ignore in future CAS / broker imports&rdquo; are
                automatically skipped when uploading new statements. Restore one here to import it
                again.
              </p>
            </div>
            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Instrument</th>
                    <th>ISIN / Ticker</th>
                    <th>Kind</th>
                    <th>Ignored at</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {!summary?.ignored_instruments?.length ? (
                    <tr>
                      <td colSpan={5} className="text-center py-4 text-[var(--cv-ink-muted)]">
                        No ignored instruments. Removing a holding from Holdings lets you ignore it
                        on future imports.
                      </td>
                    </tr>
                  ) : (
                    summary.ignored_instruments.map((inst) => (
                      <tr key={inst.instrument_id}>
                        <td className="font-semibold">{inst.name}</td>
                        <td className="font-mono-code text-[12px]">
                          {inst.isin || inst.ticker || inst.amfi_code || "—"}
                        </td>
                        <td>{inst.kind}</td>
                        <td className="font-mono-code text-[12px]">
                          {inst.ignored_at ? formatIstDate(inst.ignored_at) : "—"}
                        </td>
                        <td>
                          <button
                            type="button"
                            onClick={async () => {
                              setErrMsg(null);
                              setStatusMsg(null);
                              try {
                                await onRestoreIgnoredInstrument(inst.instrument_id);
                                setStatusMsg(
                                  `Restored '${inst.name}' — future statements will import it again.`
                                );
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error
                                    ? err.message
                                    : "Failed to restore instrument"
                                );
                              }
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                          >
                            <RotateCcw className="w-3 h-3" />
                            <span>Restore</span>
                          </button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 3. Security & Secrets */}
      {subTab === "security" && (
        <div className="space-y-4">
          {issuedPasskeyRecoveryKey && (
            <div className="cv-card p-4 sm:p-5">
              <RecoveryKeyNotice
                recoveryKey={issuedPasskeyRecoveryKey}
                title="Passkey registered. Save your recovery key."
                titleLevel="h2"
                description="This 128-bit key is shown once and stored only as a scrypt hash. Store it somewhere safe, away from this computer, to regain access if you lose your device. It will not be shown again."
                onDismiss={() => setIssuedPasskeyRecoveryKey(null)}
              />
            </div>
          )}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="cv-card p-5 space-y-3">
            <h2 className="text-[15px] font-semibold flex items-center gap-1.5">
              <KeyRound className="w-4 h-4 text-[var(--cv-accent)]" />
              <span>Registered Passkeys</span>
            </h2>

            <div className="flex items-center gap-2">
              <input
                type="text"
                value={passkeyLabel}
                onChange={(e) => setPasskeyLabel(e.target.value)}
                placeholder="Passkey label"
                className="flex-1 px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
              />
              <button
                type="button"
                disabled={busy}
                onClick={handleRegisterExtraPasskey}
                className="px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
              >
                Register new passkey
              </button>
            </div>

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Label</th>
                    <th>Created</th>
                    <th>Last used</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {passkeys.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="text-center py-4 text-[var(--cv-ink-muted)]">
                        No WebAuthn passkeys registered yet.
                      </td>
                    </tr>
                  ) : (
                    passkeys.map((pk) => (
                      <React.Fragment key={pk.id}>
                        <tr>
                          <td className="font-semibold">{pk.label}</td>
                          <td className="font-mono-code text-[12px] whitespace-nowrap">
                            {formatIstDate(pk.created_at)}
                          </td>
                          <td className="font-mono-code text-[12px] whitespace-nowrap">
                            {pk.last_used_at ? formatIst(pk.last_used_at) : "—"}
                          </td>
                          <td>
                            {confirmPasskeyId === pk.id ? (
                              <span className="text-[12px] text-[var(--cv-ink-muted)]">
                                Confirming…
                              </span>
                            ) : (
                              <button
                                type="button"
                                aria-label={`Remove passkey ${pk.label}, created ${formatIst(pk.created_at, { seconds: true })}`}
                                onClick={() => setConfirmPasskeyId(pk.id)}
                                className="text-[12px] text-[var(--cv-loss)] hover:underline"
                              >
                                Remove
                              </button>
                            )}
                          </td>
                        </tr>
                        {confirmPasskeyId === pk.id && (
                          <tr>
                            <td colSpan={4} className="bg-[var(--cv-surface-sunken)]">
                              <div className="sticky left-3 flex max-w-[calc(100vw-92px)] flex-wrap items-center gap-2 text-[12px] lg:max-w-[calc(50vw-180px)]">
                                <span className="min-w-0 break-words text-[var(--cv-ink-muted)]">
                                  Remove passkey &ldquo;{pk.label}&rdquo;? Also signs out every
                                  other device.
                                </span>
                                <button
                                  type="button"
                                  aria-label={`Remove passkey ${pk.label}, created ${formatIst(pk.created_at, { seconds: true })}`}
                                  onClick={async () => {
                                    setErrMsg(null);
                                    try {
                                      const n = await onDeletePasskey(pk.id);
                                      setConfirmPasskeyId(null);
                                      setStatusMsg(
                                        n === 0
                                          ? "Passkey removed."
                                          : `Passkey removed. ${n} other session${n === 1 ? " was" : "s were"} signed out.`
                                      );
                                    } catch (err) {
                                      setErrMsg(
                                        err instanceof Error
                                          ? err.message
                                          : "Failed to remove passkey"
                                      );
                                    }
                                  }}
                                  className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-loss)] text-white font-semibold"
                                >
                                  Remove
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setConfirmPasskeyId(null)}
                                  className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)]"
                                >
                                  Cancel
                                </button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3">
            <h2 className="text-[15px] font-semibold">
              Encrypted Secrets &amp; CAS PDF Passwords (AES-256-GCM)
            </h2>
            <p className="text-[12px] text-[var(--cv-ink-muted)]">
              Secrets prefixed with <span className="font-mono-code">cas_password</span> are tried
              automatically when uploading password-protected CAMS/KFintech/NSDL/CDSL CAS PDFs.
            </p>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setErrMsg(null);
                try {
                  await onSaveSecret(secretName, secretVal);
                  setSecretVal("");
                  setStatusMsg(`Encrypted secret '${secretName}' saved.`);
                } catch (err) {
                  setErrMsg(err instanceof Error ? err.message : "Failed to save secret");
                }
              }}
              className="space-y-2"
            >
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <input
                  required
                  value={secretName}
                  onChange={(e) => setSecretName(e.target.value)}
                  placeholder="cas_password_aarav"
                  className="px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[13px]"
                />
                <input
                  required
                  type="password"
                  value={secretVal}
                  onChange={(e) => setSecretVal(e.target.value)}
                  placeholder="Secret / CAS password"
                  className="px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
                />
              </div>
              <button
                type="submit"
                className="px-3.5 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px] font-semibold hover:border-[var(--cv-accent)]"
              >
                Save encrypted secret
              </button>
            </form>

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Secret name</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {secretNames.length === 0 ? (
                    <tr>
                      <td colSpan={2} className="text-center py-4 text-[var(--cv-ink-muted)]">
                        No encrypted secrets stored.
                      </td>
                    </tr>
                  ) : (
                    secretNames.map((n) => (
                      <tr key={n}>
                        <td className="font-mono-code font-semibold">{n}</td>
                        <td>
                          {confirmSecretName === n ? (
                            <span className="inline-flex items-center gap-1.5 text-[11px]">
                              <button
                                type="button"
                                onClick={async () => {
                                  setErrMsg(null);
                                  try {
                                    await onDeleteSecret(n);
                                    setConfirmSecretName(null);
                                    setStatusMsg(`Deleted secret '${n}'.`);
                                  } catch (err) {
                                    setErrMsg(
                                      err instanceof Error
                                        ? err.message
                                        : "Failed to delete secret"
                                    );
                                  }
                                }}
                                className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-loss)] text-white font-semibold"
                              >
                                Delete
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmSecretName(null)}
                                className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)]"
                              >
                                Cancel
                              </button>
                            </span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => setConfirmSecretName(n)}
                              className="text-[12px] text-[var(--cv-loss)] hover:underline"
                            >
                              Delete
                            </button>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3 lg:col-span-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-[15px] font-semibold flex items-center gap-1.5">
                <Lock className="w-4 h-4 text-[var(--cv-accent)]" />
                <span>Signed-in sessions</span>
              </h2>
              {confirmSignOutOthers ? (
                <span className="inline-flex items-center gap-1.5 text-[12px]">
                  <span className="text-[var(--cv-ink-muted)]">Sign out every other device?</span>
                  <button
                    type="button"
                    onClick={async () => {
                      setErrMsg(null);
                      try {
                        const n = await onSignOutOtherSessions();
                        setConfirmSignOutOthers(false);
                        setStatusMsg(
                          n === 0
                            ? "There were no other sessions."
                            : `Signed out ${n} other session${n === 1 ? "" : "s"}.`
                        );
                      } catch (err) {
                        setErrMsg(err instanceof Error ? err.message : "Failed to sign out");
                      }
                    }}
                    className="px-2.5 py-1 rounded-[4px] bg-[var(--cv-loss)] text-white font-semibold"
                  >
                    Sign out others
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmSignOutOthers(false)}
                    className="px-2 py-1 rounded-[4px] border border-[var(--cv-rule)]"
                  >
                    Cancel
                  </button>
                </span>
              ) : (
                <button
                  type="button"
                  disabled={sessions.filter((x) => !x.current).length === 0}
                  onClick={() => setConfirmSignOutOthers(true)}
                  className="px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px] font-semibold hover:border-[var(--cv-accent)] disabled:opacity-50 disabled:hover:border-[var(--cv-rule-strong)]"
                >
                  Sign out all other sessions
                </button>
              )}
            </div>
            <p className="text-[12px] text-[var(--cv-ink-muted)]">
              Every browser that is signed in to this workbench. Sessions last 7 days. If you do
              not recognise one, sign it out, then create a new recovery key below.
            </p>
            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Device</th>
                    <th>Signed in</th>
                    <th>Last seen</th>
                    <th>Expires</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="text-center py-4 text-[var(--cv-ink-muted)]">
                        No active sessions.
                      </td>
                    </tr>
                  ) : (
                    sessions.map((x) => (
                      <tr key={x.id}>
                        <td className="font-semibold">
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                            <span>{x.user_agent}</span>
                            {x.current && (
                              <span className="inline-block whitespace-nowrap px-1.5 py-0.5 text-[11px] rounded-[4px] border border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] font-semibold">
                                This device
                              </span>
                            )}
                            {x.scope !== "full" && (
                              <span className="text-[11px] font-normal text-[var(--cv-ink-muted)]">
                                recovery sign-in
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="font-mono-code text-[12px]">{formatIst(x.created_at)}</td>
                        <td className="font-mono-code text-[12px]">{formatIst(x.last_seen_at)}</td>
                        <td className="font-mono-code text-[12px]">{formatIstDate(x.expires_at)}</td>
                        <td>
                          {x.current ? (
                            <span className="text-[12px] text-[var(--cv-ink-muted)]">—</span>
                          ) : (
                            <button
                              type="button"
                              aria-label={`Sign out session: ${x.user_agent}, signed in ${formatIst(x.created_at, { seconds: true })}`}
                              onClick={async () => {
                                setErrMsg(null);
                                try {
                                  await onSignOutSession(x.id);
                                  setStatusMsg(`Signed out ${x.user_agent}.`);
                                } catch (err) {
                                  setErrMsg(
                                    err instanceof Error ? err.message : "Failed to sign out"
                                  );
                                }
                              }}
                              className="text-[12px] text-[var(--cv-loss)] hover:underline"
                            >
                              Sign out
                            </button>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          <div className="cv-card p-5 space-y-3 lg:col-span-2">
            <h2 className="text-[15px] font-semibold flex items-center gap-1.5">
              <KeyRound className="w-4 h-4 text-[var(--cv-accent)]" />
              <span>Recovery key</span>
            </h2>
            <p className="text-[12px] text-[var(--cv-ink-muted)]">
              {recoveryKeyStatus?.active
                ? `You have an unused recovery key (made ${recoveryKeyStatus.created_at ? formatIstDate(recoveryKeyStatus.created_at) : "earlier"}). It lets you sign in once if you lose every passkey.`
                : recoveryKeyStatus?.used_at
                  ? `Your recovery key was used on ${formatIstDate(recoveryKeyStatus.used_at)} and no longer works. Create a new one so you are not locked out if you lose your passkeys.`
                  : "You have no recovery key. Create one so you are not locked out if you lose your passkeys."}{" "}
              A new key replaces the old one, which then stops working. Keep it somewhere safe,
              away from this computer.
            </p>
            {confirmRecoveryKey ? (
              <div className="flex flex-wrap items-center gap-2 text-[12px]">
                <span className="text-[var(--cv-ink-muted)]">
                  {recoveryKeyStatus?.active
                    ? "Replace the current recovery key?"
                    : "Create a recovery key?"}
                </span>
                <button
                  type="button"
                  onClick={async () => {
                    setErrMsg(null);
                    try {
                      setNewRecoveryKey(await onCreateRecoveryKey());
                      setIssuedPasskeyRecoveryKey(null);
                      setConfirmRecoveryKey(false);
                    } catch (err) {
                      setErrMsg(
                        err instanceof Error ? err.message : "Failed to create recovery key"
                      );
                    }
                  }}
                  className="px-3 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] font-semibold"
                >
                  {recoveryKeyStatus?.active ? "Replace key" : "Create key"}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmRecoveryKey(false)}
                  className="px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)]"
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmRecoveryKey(true)}
                className="px-3.5 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px] font-semibold hover:border-[var(--cv-accent)]"
              >
                {recoveryKeyStatus?.active ? "Create a new recovery key" : "Create a recovery key"}
              </button>
            )}
            {newRecoveryKey && (
              <RecoveryKeyNotice
                recoveryKey={newRecoveryKey.recovery_key}
                title="Save this recovery key now (shown once). The old key no longer works."
                onDismiss={() => setNewRecoveryKey(null)}
              />
            )}
          </div>
          </div>
        </div>
      )}

      {/* 4. MCP & AI Agents */}
      {subTab === "mcp" && (
        <div className="space-y-5">
          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-[16px] font-semibold flex flex-wrap items-center gap-2">
                  <span>Network Streamable HTTP MCP</span>
                  <span className="px-2 py-0.5 text-[11px] rounded-[4px] border border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]">
                    Read-only SQLite enforced
                  </span>
                </h2>
                <p className="text-[12px] text-[var(--cv-ink-muted)] mt-1">
                  Allows AI clients on other machines to query your portfolio at{" "}
                  <span className="font-mono-code text-[var(--cv-ink)]">
                    {summary?.mcp_http_url || "/mcp"}
                  </span>{" "}
                  using a Bearer token. Also available standalone via{" "}
                  <span className="font-mono-code">chavanni mcp --http --port 8766</span>, which
                  listens on this machine only and serves plain HTTP; put a TLS proxy in front
                  before using it from another machine.
                </p>
              </div>

              <ToggleSwitch
                checked={!!summary?.mcp_http_enabled}
                label={summary?.mcp_http_enabled ? "Enabled" : "Disabled"}
                ariaLabel="Toggle Network Streamable HTTP MCP"
                onChange={async (nextBool) => {
                  setErrMsg(null);
                  try {
                    await onUpdatePreferences({ mcp_http_enabled: nextBool ? "true" : "false" });
                    setStatusMsg(
                      nextBool
                        ? "Network Streamable HTTP MCP enabled."
                        : "Network Streamable HTTP MCP disabled."
                    );
                  } catch (err) {
                    setErrMsg(err instanceof Error ? err.message : "Failed to update preference");
                  }
                }}
              />
            </div>
          </div>

          {/* Create Bearer Token */}
          <div className="cv-card p-5 space-y-3">
            <h3 className="text-[14px] font-semibold">Issue MCP Bearer token</h3>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setErrMsg(null);
                try {
                  const res = await onCreateMcpToken(
                    tokenLabel,
                    tokenExpiry === "" ? null : Number(tokenExpiry),
                    tokenPanIds.length > 0 ? tokenPanIds : null
                  );
                  setCreatedToken(res);
                  setTokenLabel("");
                  // Back to the safe defaults, so the next token is not made with this one's
                  // "never expires" or PAN choice by accident.
                  setTokenExpiry("90");
                  setTokenPanIds([]);
                } catch (err) {
                  setErrMsg(err instanceof Error ? err.message : "Failed to create token");
                }
              }}
              className="flex flex-wrap items-center gap-2"
            >
              <input
                type="text"
                required
                value={tokenLabel}
                onChange={(e) => setTokenLabel(e.target.value)}
                placeholder="Client name (e.g. Laptop Claude Code)"
                className="flex-1 min-w-[220px] px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
              />
              <label className="inline-flex items-center gap-1.5 text-[12px] text-[var(--cv-ink-muted)]">
                <span>Expires</span>
                <select
                  value={tokenExpiry}
                  onChange={(e) => setTokenExpiry(e.target.value)}
                  aria-label="Token expiry"
                  className="px-2 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px] text-[var(--cv-ink)]"
                >
                  <option value="30">in 30 days</option>
                  <option value="90">in 90 days</option>
                  <option value="365">in 1 year</option>
                  <option value="">never</option>
                </select>
              </label>
              <button
                type="submit"
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>Create token</span>
              </button>
            </form>
            <fieldset className="text-[12px]">
              <legend className="text-[var(--cv-ink-muted)] mb-1">
                Which PANs can this token read?{" "}
                {tokenPanIds.length === 0 ? (
                  <span className="text-[var(--cv-ink)]">All PANs</span>
                ) : (
                  <span className="text-[var(--cv-ink)]">
                    Only the {tokenPanIds.length} ticked below
                  </span>
                )}
              </legend>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                {pans.map((p) => (
                  <label key={p.pan_id} className="inline-flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={tokenPanIds.includes(p.pan_id)}
                      onChange={(e) =>
                        setTokenPanIds((prev) =>
                          e.target.checked
                            ? [...prev, p.pan_id]
                            : prev.filter((id) => id !== p.pan_id)
                        )
                      }
                    />
                    <span>
                      {maskPanText(p.label)} · {maskPan(p.pan)}
                    </span>
                  </label>
                ))}
              </div>
              <p className="mt-1 text-[var(--cv-ink-muted)]">
                Leave all unticked to allow every PAN. A limited token cannot see, or ask for, any
                other PAN in any tool.
              </p>
            </fieldset>

            {createdToken && (
              <div className="p-3.5 rounded-[6px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] space-y-2">
                <div className="flex items-center justify-between gap-2 text-[12px] font-semibold text-[var(--cv-gain)]">
                  <span className="flex items-center gap-1.5">
                    <ShieldCheck className="w-4 h-4" />
                    Copy your new MCP Bearer token now (shown once):
                  </span>
                  <button
                    type="button"
                    onClick={() => copyText("tok", createdToken.token)}
                    className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-[4px] border border-[var(--cv-gain)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink)]"
                  >
                    {copiedKey === "tok" ? (
                      <Check className="w-3 h-3 text-[var(--cv-gain)]" aria-hidden="true" />
                    ) : (
                      <Copy className="w-3 h-3" aria-hidden="true" />
                    )}
                    <span>{copiedKey === "tok" ? "Copied" : "Copy"}</span>
                  </button>
                </div>
                {copyFailedKey === "tok" && (
                  <p role="status" className="text-[11px] text-[var(--cv-warning)]">
                    Couldn&apos;t copy automatically — select the token and copy it by hand.
                  </p>
                )}
                <div className="font-mono-code text-[13px] p-2.5 rounded-[5px] bg-[var(--cv-surface-raised)] border border-[var(--cv-rule)] select-all break-all">
                  {createdToken.token}
                </div>
                <div className="text-[12px] text-[var(--cv-ink-muted)]">
                  {createdToken.expires_at
                    ? `Expires ${formatIstDate(createdToken.expires_at)}.`
                    : "Never expires."}{" "}
                  {createdToken.allowed_pans
                    ? `Limited to ${createdToken.allowed_pans.map((p) => maskPanText(p.label)).join(", ")}.`
                    : "Can read all PANs."}
                </div>
              </div>
            )}

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Label</th>
                    <th>Prefix</th>
                    <th>Created</th>
                    <th>Last used</th>
                    <th>Expires</th>
                    <th>PANs</th>
                    <th>Status</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {mcpTokens.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="text-center py-4 text-[var(--cv-ink-muted)]">
                        No MCP tokens issued yet. Create one above for remote agents.
                      </td>
                    </tr>
                  ) : (
                    mcpTokens.map((t) => (
                      <tr key={t.id}>
                        <td className="font-semibold">{t.label}</td>
                        <td className="font-mono-code text-[12px]">{t.token_prefix}…</td>
                        <td className="font-mono-code text-[12px]">{formatIstDate(t.created_at)}</td>
                        <td className="font-mono-code text-[12px]">
                          {t.last_used_at ? formatIst(t.last_used_at) : "—"}
                        </td>
                        <td className="font-mono-code text-[12px]">
                          {t.expires_at ? formatIstDate(t.expires_at) : "No expiry"}
                        </td>
                        <td className="text-[12px]">
                          {t.allowed_pans
                            ? t.allowed_pans.map((p) => maskPanText(p.label)).join(", ")
                            : "All PANs"}
                        </td>
                        <td>
                          {t.revoked_at ? (
                            <span className="text-[var(--cv-ink-muted)]">Revoked</span>
                          ) : t.expired ? (
                            <span className="text-[var(--cv-loss)] font-semibold">Expired</span>
                          ) : (
                            <span className="text-[var(--cv-gain)] font-semibold">Active</span>
                          )}
                        </td>
                        <td>
                          {!t.revoked_at &&
                            (confirmRevokeId === t.id ? (
                              <span className="inline-flex items-center gap-1.5 text-[11px]">
                                <button
                                  type="button"
                                  onClick={async () => {
                                    setErrMsg(null);
                                    try {
                                      await onRevokeMcpToken(t.id);
                                      setConfirmRevokeId(null);
                                      setStatusMsg(`Revoked MCP token '${t.label}'.`);
                                    } catch (err) {
                                      setErrMsg(
                                        err instanceof Error
                                          ? err.message
                                          : "Failed to revoke token"
                                      );
                                    }
                                  }}
                                  className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-loss)] text-white font-semibold"
                                >
                                  Revoke
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setConfirmRevokeId(null)}
                                  className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)]"
                                >
                                  Cancel
                                </button>
                              </span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => setConfirmRevokeId(t.id)}
                                className="inline-flex items-center gap-1 text-[12px] text-[var(--cv-loss)] hover:underline"
                              >
                                <Trash2 className="w-3 h-3" />
                                <span>Revoke</span>
                              </button>
                            ))}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Client Configuration Snippets */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="cv-card overflow-hidden">
              <div className="px-4 py-2.5 border-b border-[var(--cv-rule)] bg-[var(--cv-surface)] flex items-center justify-between">
                <h3 className="text-[13px] font-semibold">
                  Remote Client Config (Streamable HTTP)
                </h3>
                <button
                  type="button"
                  onClick={() => copyText("http_cfg", httpConfigSnippet)}
                  className="inline-flex items-center gap-1 text-[12px] px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)]"
                >
                  {copiedKey === "http_cfg" ? (
                    <Check className="w-3 h-3 text-[var(--cv-gain)]" aria-hidden="true" />
                  ) : (
                    <Copy className="w-3 h-3" aria-hidden="true" />
                  )}
                  <span>{copiedKey === "http_cfg" ? "Copied" : "Copy"}</span>
                </button>
              </div>
              {copyFailedKey === "http_cfg" && (
                <p role="status" className="px-4 pt-2 text-[11px] text-[var(--cv-warning)]">
                  Couldn&apos;t copy automatically — select the text and copy it by hand.
                </p>
              )}
              <pre className="p-4 font-mono-code text-[11.5px] overflow-x-auto">
                {httpConfigSnippet}
              </pre>
            </div>

            <div className="cv-card overflow-hidden">
              <div className="px-4 py-2.5 border-b border-[var(--cv-rule)] bg-[var(--cv-surface)] flex items-center justify-between">
                <h3 className="text-[13px] font-semibold">Local Client Config (stdio)</h3>
                <button
                  type="button"
                  onClick={() => copyText("stdio_cfg", stdioConfigSnippet)}
                  className="inline-flex items-center gap-1 text-[12px] px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)]"
                >
                  {copiedKey === "stdio_cfg" ? (
                    <Check className="w-3 h-3 text-[var(--cv-gain)]" aria-hidden="true" />
                  ) : (
                    <Copy className="w-3 h-3" aria-hidden="true" />
                  )}
                  <span>{copiedKey === "stdio_cfg" ? "Copied" : "Copy"}</span>
                </button>
              </div>
              {copyFailedKey === "stdio_cfg" && (
                <p role="status" className="px-4 pt-2 text-[11px] text-[var(--cv-warning)]">
                  Couldn&apos;t copy automatically — select the text and copy it by hand.
                </p>
              )}
              <pre className="p-4 font-mono-code text-[11.5px] overflow-x-auto">
                {stdioConfigSnippet}
              </pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
