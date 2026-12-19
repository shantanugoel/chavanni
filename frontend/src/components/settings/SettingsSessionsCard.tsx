import { Lock } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { formatIst, formatIstDate } from "../../lib/istDate";

type SessionDto = components["schemas"]["SessionDto"];

export const SettingsSessionsCard: React.FC<{
  sessions: SessionDto[];
  confirmSignOutOthers: boolean;
  setConfirmSignOutOthers: React.Dispatch<React.SetStateAction<boolean>>;
  onSignOutOtherSessions: () => Promise<number>;
  onSignOutSession: (id: number) => Promise<void>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({
  sessions,
  confirmSignOutOthers,
  setConfirmSignOutOthers,
  onSignOutOtherSessions,
  onSignOutSession,
  setErrMsg,
  setStatusMsg,
}) => (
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
            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto" tabIndex={0}>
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
  );
