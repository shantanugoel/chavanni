import React, { useEffect, useState } from "react";
import { BrandMark } from "../components/common/BrandMark";
import type { ThemeMode } from "../components/shell/AppShell";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Input } from "../components/ui/Field";
import { SegmentedControl } from "../components/ui/SegmentedControl";
import {
  CheckIcon,
  CopyIcon,
  DatabaseIcon,
  KeyIcon,
  LockIcon,
  MonitorIcon,
  MoonIcon,
  ShieldCheckIcon,
  SunIcon,
  TaxIcon,
} from "../components/ui/icons";

export interface AuthScreenProps {
  hasPasskeys: boolean;
  rpId: string;
  scope?: string | null;
  dataMode?: "real" | "sample";
  themeMode?: ThemeMode;
  onCycleTheme?: () => void;
  onAuthenticated: () => void;
  webauthnError?: string | null;
}

async function readErrorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (body && typeof body.detail === "string" && body.detail) return body.detail;
  } catch {
    // Non-JSON response (e.g. proxy 502 HTML)
  }
  return `${fallback} (${res.status})`;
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

export const AuthScreen: React.FC<AuthScreenProps> = ({
  hasPasskeys,
  rpId,
  scope,
  dataMode = "real",
  themeMode = "system",
  onCycleTheme,
  onAuthenticated,
  webauthnError = null,
}) => {
  const [mode, setMode] = useState<"passkey" | "recovery" | "bootstrap">(
    scope === "passkey_recovery_only" || !hasPasskeys ? "bootstrap" : "passkey"
  );
  useEffect(() => {
    if (scope === "passkey_recovery_only") {
      setMode("bootstrap");
    }
  }, [scope]);

  const [bootstrapToken, setBootstrapToken] = useState("");
  const [cliTab, setCliTab] = useState<"local" | "docker">("local");
  const [copiedCli, setCopiedCli] = useState(false);
  const [recoveryKey, setRecoveryKey] = useState("");
  const [issuedRecoveryKey, setIssuedRecoveryKey] = useState<string | null>(null);
  const [copiedRecovery, setCopiedRecovery] = useState(false);
  const [recoveryConfirmed, setRecoveryConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cliCommand =
    cliTab === "local"
      ? "uv run chavanni auth bootstrap"
      : "docker compose exec web chavanni auth bootstrap";

  const copyText = async (text: string, onDone: () => void) => {
    try {
      await navigator.clipboard.writeText(text);
      onDone();
    } catch {
      // ignore clipboard errors on non-HTTPS contexts
    }
  };

  const handlePasskeyLogin = async () => {
    if (webauthnError) return;
    setBusy(true);
    setError(null);
    try {
      const optRes = await fetch("/api/auth/login/options", { method: "POST" });
      if (!optRes.ok)
        throw new Error(await readErrorDetail(optRes, "Failed to get passkey options"));
      const { challenge_id, options } = await optRes.json();

      const publicKey: PublicKeyCredentialRequestOptions = {
        ...options,
        challenge: base64urlToBuffer(options.challenge),
        allowCredentials: (options.allowCredentials || []).map(
          (c: { id: string; type: PublicKeyCredentialType }) => ({
            ...c,
            id: base64urlToBuffer(c.id),
          })
        ),
      };
      const cred = (await navigator.credentials.get({ publicKey })) as PublicKeyCredential | null;
      if (!cred) throw new Error("Passkey prompt cancelled.");
      const resp = cred.response as AuthenticatorAssertionResponse;

      const verRes = await fetch("/api/auth/login/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          challenge_id,
          credential: {
            id: cred.id,
            rawId: bufferToBase64url(cred.rawId),
            type: cred.type,
            response: {
              authenticatorData: bufferToBase64url(resp.authenticatorData),
              clientDataJSON: bufferToBase64url(resp.clientDataJSON),
              signature: bufferToBase64url(resp.signature),
              userHandle: resp.userHandle ? bufferToBase64url(resp.userHandle) : null,
            },
          },
        }),
      });
      if (!verRes.ok) throw new Error(await readErrorDetail(verRes, "Passkey verification failed"));
      onAuthenticated();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Authentication failed");
    } finally {
      setBusy(false);
    }
  };

  const handleRegisterPasskey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (webauthnError) return;
    setBusy(true);
    setError(null);
    try {
      const optRes = await fetch("/api/auth/register/options", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bootstrap_token: bootstrapToken || null, label: "Primary Passkey" }),
      });
      if (!optRes.ok) throw new Error(await readErrorDetail(optRes, "Bootstrap token rejected"));
      const { challenge_id, options } = await optRes.json();

      const publicKey: PublicKeyCredentialCreationOptions = {
        ...options,
        challenge: base64urlToBuffer(options.challenge),
        user: {
          ...options.user,
          id: base64urlToBuffer(options.user.id),
        },
        excludeCredentials: (options.excludeCredentials || []).map(
          (c: { id: string; type: PublicKeyCredentialType }) => ({
            ...c,
            id: base64urlToBuffer(c.id),
          })
        ),
      };
      const cred = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential | null;
      if (!cred) throw new Error("Passkey registration cancelled.");
      const resp = cred.response as AuthenticatorAttestationResponse;

      const verRes = await fetch("/api/auth/register/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          challenge_id,
          bootstrap_token: bootstrapToken || null,
          label: "Primary Passkey",
          credential: {
            id: cred.id,
            rawId: bufferToBase64url(cred.rawId),
            type: cred.type,
            response: {
              attestationObject: bufferToBase64url(resp.attestationObject),
              clientDataJSON: bufferToBase64url(resp.clientDataJSON),
              transports: resp.getTransports ? resp.getTransports() : [],
            },
          },
        }),
      });
      if (!verRes.ok)
        throw new Error(await readErrorDetail(verRes, "Registration verification failed"));
      const data = await verRes.json();
      if (data.recovery_key) {
        setIssuedRecoveryKey(data.recovery_key);
      } else {
        onAuthenticated();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Passkey registration failed");
    } finally {
      setBusy(false);
    }
  };

  const handleRecoveryLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/auth/recovery/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ recovery_key: recoveryKey }),
      });
      if (!res.ok) throw new Error(await readErrorDetail(res, "Invalid recovery key"));
      setMode("bootstrap");
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Recovery failed");
    } finally {
      setBusy(false);
    }
  };

  const ThemeIcon = themeMode === "light" ? SunIcon : themeMode === "dark" ? MoonIcon : MonitorIcon;

  return (
    <div className="min-h-dvh grid grid-cols-1 lg:grid-cols-[1.05fr_1fr] bg-surface text-ink">
      {/* Left Brand Showcase Vault */}
      <section className="flex flex-col justify-between border-b border-rule p-8 sm:p-12 lg:border-b-0 lg:border-r lg:p-16">
        <div className="flex items-center gap-3">
          <BrandMark size={38} />
          <div>
            <div className="text-xl font-semibold text-ink">Chavanni</div>
            <div className="text-2xs text-ink-muted">
              Indian Family Wealth Ledger
            </div>
          </div>
        </div>

        <div className="my-10 lg:my-0 max-w-md space-y-6">
          <h1 className="text-3xl font-semibold text-ink sm:text-4xl">
            Your family&apos;s money, accounted on your own ledger.
          </h1>
          <p className="max-w-prose text-base leading-relaxed text-ink-muted">
            Mutual funds, stocks, ETFs, SGBs, EPF and PPF across every family PAN. Stored on your
            computer, with tax worksheets you can check.
          </p>

          <ul className="space-y-3 pt-2 text-sm text-ink-muted">
            <li className="flex items-start gap-2.5">
              <DatabaseIcon className="w-4 h-4 text-brand shrink-0 mt-0.5" />
              <span>
                <strong className="font-medium text-ink">Private ledger:</strong>{" "}
                every transaction is kept in a dated history you can review, edit or reverse, with
                exact statement reconciliation.
              </span>
            </li>
            <li className="flex items-start gap-2.5">
              <TaxIcon className="w-4 h-4 text-brand shrink-0 mt-0.5" />
              <span>
                <strong className="font-medium text-ink">Multi-PAN tax:</strong>{" "}
                Schedule 112A, grandfathering, harvesting and dividends across years.
              </span>
            </li>
            <li className="flex items-start gap-2.5">
              <LockIcon className="w-4 h-4 text-brand shrink-0 mt-0.5" />
              <span>
                <strong className="font-medium text-ink">Local-first:</strong>{" "}
                bulk AMFI/NSE feeds, no paid APIs, read-only MCP for AI tools.
              </span>
            </li>
          </ul>
        </div>

        <div className="text-xs text-ink-muted">
          Self-hosted · No telemetry · Passkey protected
        </div>
      </section>

      {/* Right Authentication Card */}
      <section className="relative flex flex-col items-center justify-center gap-4 px-6 pb-6 pt-6 sm:p-10">
        {onCycleTheme && (
          <Button
            onClick={onCycleTheme}
            title={`Theme: ${themeMode}`}
            aria-label={`Switch theme, currently ${themeMode}`}
            variant="secondary"
            size="sm"
            className="self-end sm:absolute sm:top-5 sm:right-5"
          >
            <ThemeIcon className="w-3.5 h-3.5" />
            <span className="capitalize">{themeMode}</span>
          </Button>
        )}

        <div className="w-full max-w-md cv-card p-6 sm:p-8 space-y-5">
          {dataMode === "sample" && (
            <div
              role="status"
              className="p-3 rounded-md border border-gold/60 bg-gold-soft text-sm leading-relaxed"
            >
              <strong>Sample data is active.</strong> Sign in to explore the made-up sample
              portfolio or leave sample data from the banner inside the app.
            </div>
          )}
          {webauthnError && (
            <div
              role="alert"
              className="p-3.5 rounded-md border border-error bg-error-soft text-error text-sm leading-relaxed font-medium"
            >
              {webauthnError}
            </div>
          )}
          {issuedRecoveryKey ? (
            <div className="space-y-4">
              <div className="flex items-center gap-2 text-gain font-medium text-base">
                <ShieldCheckIcon className="w-5 h-5 shrink-0" />
                <span>Passkey registered. Save your recovery key.</span>
              </div>
              <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
                This recovery key is shown once and stored only as a one-way hash. Keep it in your
                password manager to regain access if you lose your device.
              </p>

              <div className="space-y-2">
                <div className="font-mono text-md p-3.5 rounded-md border border-rule-strong bg-surface-sunken text-center select-all break-all">
                  {issuedRecoveryKey}
                </div>
                <Button
                  onClick={() =>
                    copyText(issuedRecoveryKey, () => {
                      setCopiedRecovery(true);
                      setTimeout(() => setCopiedRecovery(false), 1800);
                    })
                  }
                  variant="secondary"
                  size="sm"
                  className="w-full"
                >
                  {copiedRecovery ? (
                    <>
                      <CheckIcon className="w-3.5 h-3.5 text-gain" />
                      <span>Copied recovery key</span>
                    </>
                  ) : (
                    <>
                      <CopyIcon className="w-3.5 h-3.5" />
                      <span>Copy recovery key</span>
                    </>
                  )}
                </Button>
              </div>

              <label className="flex items-start gap-2.5 p-2.5 rounded-md border border-rule bg-surface text-xs cursor-pointer">
                <input
                  type="checkbox"
                  checked={recoveryConfirmed}
                  onChange={(e) => setRecoveryConfirmed(e.target.checked)}
                  className="mt-0.5"
                />
                <span>I have saved this recovery key in a safe place.</span>
              </label>

              <Button
                disabled={!recoveryConfirmed}
                onClick={onAuthenticated}
                variant="primary"
                size="lg"
                className="w-full"
              >
                Continue to Ledger Workbench
              </Button>
            </div>
          ) : mode === "passkey" ? (
            <div className="space-y-5">
              <div>
                <h2 className="text-xl font-semibold">Unlock your ledger</h2>
                <p className="max-w-prose text-sm text-ink-muted mt-1">
                  Sign in with your hardware key, Touch ID, or browser passkey.
                </p>
              </div>

              <Button
                disabled={busy || Boolean(webauthnError)}
                onClick={handlePasskeyLogin}
                variant="primary"
                size="lg"
                className="w-full"
              >
                <KeyIcon className="w-4 h-4" />
                <span>{busy ? "Waiting for passkey…" : "Sign in with passkey"}</span>
              </Button>

              <div className="pt-2 border-t border-rule flex items-center justify-between text-xs">
                <Button
                  disabled={Boolean(webauthnError)}
                  onClick={() => {
                    setError(null);
                    setMode("recovery");
                  }}
                  variant="link"
                  size="sm"
                >
                  Use 128-bit recovery key
                </Button>
                {rpId && (
                  <span className="font-mono text-2xs text-ink-muted">
                    RP: {rpId}
                  </span>
                )}
              </div>
            </div>
          ) : mode === "recovery" ? (
            <form onSubmit={handleRecoveryLogin} className="space-y-4">
              <div>
                <h2 className="text-xl font-semibold">Recover access</h2>
                <p className="max-w-prose text-sm text-ink-muted mt-1">
                  Enter your one-time 128-bit recovery key to register a replacement passkey.
                </p>
              </div>

              <label className="block text-xs font-medium text-ink-muted">
                Recovery key
                <Input
                  type="text"
                  value={recoveryKey}
                  onChange={(e) => setRecoveryKey(e.target.value)}
                  placeholder="XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XX"
                  fieldSize="md"
                  mono className="mt-1.5 w-full"
                  required
                />
              </label>

              <Button
                type="submit"
                disabled={busy}
                variant="primary"
                size="lg"
                className="w-full"
              >
                {busy ? "Verifying…" : "Verify recovery key"}
              </Button>

              {hasPasskeys && (
                <div className="text-center pt-1">
                  <Button
                    onClick={() => {
                      setError(null);
                      setMode("passkey");
                    }}
                    variant="link"
                    size="sm"
                  >
                    Back to passkey sign in
                  </Button>
                </div>
              )}
            </form>
          ) : (
            <form onSubmit={handleRegisterPasskey} className="space-y-4">
              <div>
                <Badge tone="accent" className="mb-2">
                  {hasPasskeys ? "Recovery Setup" : "First-Time Setup"}
                </Badge>
                <h2 className="text-xl font-semibold">
                  {hasPasskeys ? "Register replacement passkey" : "Create your owner passkey"}
                </h2>
                <p className="max-w-prose text-sm text-ink-muted mt-1 leading-relaxed">
                  {hasPasskeys
                    ? "Your recovery key was verified. Register a new passkey to restore full access."
                    : "Generate a 15-minute bootstrap token in your terminal to bind this device."}
                </p>
              </div>

              {!hasPasskeys && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-2xs font-medium text-ink-muted">
                      Step 1 · Generate token
                    </span>
                    <SegmentedControl
                      ariaLabel="Where Chavanni runs"
                      value={cliTab}
                      onChange={setCliTab}
                      options={[
                        { value: "local", label: "Local CLI" },
                        { value: "docker", label: "Docker" },
                      ]}
                    />
                  </div>
                  <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-sm border border-rule bg-surface-sunken">
                    <code className="font-mono text-xs text-ink truncate">
                      {cliCommand}
                    </code>
                    <Button
                      aria-label="Copy CLI command"
                      onClick={() =>
                        copyText(cliCommand, () => {
                          setCopiedCli(true);
                          setTimeout(() => setCopiedCli(false), 1600);
                        })
                      }
                      variant="secondary"
                      size="xs"
                      className="shrink-0"
                    >
                      {copiedCli ? (
                        <CheckIcon className="w-3 h-3 text-gain" />
                      ) : (
                        <CopyIcon className="w-3 h-3" />
                      )}
                      <span>{copiedCli ? "Copied" : "Copy"}</span>
                    </Button>
                  </div>
                </div>
              )}

              {!hasPasskeys && (
                <label className="block">
                  <span className="text-2xs font-medium text-ink-muted">
                    Step 2 · Paste bootstrap token
                  </span>
                  <Input
                    type="text"
                    value={bootstrapToken}
                    onChange={(e) => setBootstrapToken(e.target.value)}
                    placeholder="Paste token from terminal…"
                    fieldSize="md"
                    mono className="mt-1.5 w-full"
                    required
                  />
                </label>
              )}

              <Button
                type="submit"
                disabled={busy || Boolean(webauthnError)}
                variant="primary"
                size="lg"
                className="w-full"
              >
                {busy ? "Creating passkey…" : "Register passkey"}
              </Button>

              {(hasPasskeys || rpId) && (
              <div className="pt-2 border-t border-rule flex items-center justify-between text-2xs text-ink-muted">
                {hasPasskeys ? (
                  <Button
                    onClick={() => setMode("passkey")}
                    variant="link"
                    size="sm"
                  >
                    Back to passkey sign in
                  </Button>
                ) : (
                  <span>Sign-in address: {rpId}</span>
                )}
              </div>
              )}
            </form>
          )}

          {error && (
            <div
              role="alert"
              className="p-3 rounded-md border border-error bg-error-soft text-error text-xs"
            >
              {error}
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
