import { Check, Copy, Plus, ShieldCheck, Trash2 } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { ToggleSwitch } from "../common/ToggleSwitch";
import { formatIst, formatIstDate } from "../../lib/istDate";
import { maskPan, maskPanText } from "../../lib/pan";
import { SettingsMcpConfig } from "./SettingsMcpConfig";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type McpTokenDto = components["schemas"]["McpTokenDto"];
type McpTokenCreatedResponse = components["schemas"]["McpTokenCreatedResponse"];
type PanDto = components["schemas"]["PanDto"];
type PreferencesUpdateResponse = components["schemas"]["PreferencesUpdateResponse"];

export const SettingsMcpTab: React.FC<{
  summary: SettingsSummaryResponse | null;
  mcpTokens: McpTokenDto[];
  pans: PanDto[];
  tokenLabel: string;
  setTokenLabel: React.Dispatch<React.SetStateAction<string>>;
  createdToken: McpTokenCreatedResponse | null;
  setCreatedToken: React.Dispatch<React.SetStateAction<McpTokenCreatedResponse | null>>;
  tokenExpiry: string;
  setTokenExpiry: React.Dispatch<React.SetStateAction<string>>;
  tokenPanIds: string[];
  setTokenPanIds: React.Dispatch<React.SetStateAction<string[]>>;
  confirmRevokeId: number | null;
  setConfirmRevokeId: React.Dispatch<React.SetStateAction<number | null>>;
  copiedKey: string | null;
  copyFailedKey: string | null;
  copyText: (key: string, text: string) => Promise<void>;
  httpConfigSnippet: string;
  stdioConfigSnippet: string;
  onCreateMcpToken: (label: string, expiresInDays: number | null, panIds: string[] | null) => Promise<McpTokenCreatedResponse>;
  onRevokeMcpToken: (id: number) => Promise<void>;
  onUpdatePreferences: (prefs: Record<string, string>, confirmBackupSecondDir?: boolean) => Promise<PreferencesUpdateResponse>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({
  summary,
  mcpTokens,
  pans,
  tokenLabel,
  setTokenLabel,
  createdToken,
  setCreatedToken,
  tokenExpiry,
  setTokenExpiry,
  tokenPanIds,
  setTokenPanIds,
  confirmRevokeId,
  setConfirmRevokeId,
  copiedKey,
  copyFailedKey,
  copyText,
  httpConfigSnippet,
  stdioConfigSnippet,
  onCreateMcpToken,
  onRevokeMcpToken,
  onUpdatePreferences,
  setErrMsg,
  setStatusMsg,
}) => (
    <div className="space-y-5">
          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-[16px] font-semibold flex flex-wrap items-center gap-2">
                  <span>Connect AI assistants (read-only)</span>
                  <span className="px-2 py-0.5 text-[11px] rounded-[4px] border border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]">
                    Read-only access enforced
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
                      className="h-6 w-6 shrink-0"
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

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto" tabIndex={0}>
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

      <SettingsMcpConfig
        httpConfigSnippet={httpConfigSnippet}
        stdioConfigSnippet={stdioConfigSnippet}
        copiedKey={copiedKey}
        copyFailedKey={copyFailedKey}
        copyText={copyText}
      />
    </div>
  );
