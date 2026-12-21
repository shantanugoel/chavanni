import React from "react";
import type { components } from "../../api/schema";
import { formatIst, formatIstDate } from "../../lib/istDate";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { LockIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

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
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="text-md font-medium flex items-center gap-1.5">
                <LockIcon className="w-4 h-4 text-accent" />
                <span>Signed-in sessions</span>
              </h2>
              {confirmSignOutOthers ? (
                <span className="inline-flex items-center gap-1.5 text-xs">
                  <span className="text-ink-muted">Sign out every other device?</span>
                  <Button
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
                    variant="danger"
                    size="sm"
                  >
                    Sign out others
                  </Button>
                  <Button
                    onClick={() => setConfirmSignOutOthers(false)}
                    variant="secondary"
                    size="xs"
                  >
                    Cancel
                  </Button>
                </span>
              ) : (
                <Button
                  disabled={sessions.filter((x) => !x.current).length === 0}
                  onClick={() => setConfirmSignOutOthers(true)}
                  variant="secondary"
                  size="md"
                >
                  Sign out all other sessions
                </Button>
              )}
            </div>
            <p className="max-w-prose text-xs text-ink-muted">
              Every browser that is signed in to this workbench. Sessions last 7 days. If you do
              not recognise one, sign it out, then create a new recovery key below.
            </p>
            <ScrollArea label="Signed-in sessions">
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
                      <td colSpan={5} className="text-center py-4 text-ink-muted">
                        No active sessions.
                      </td>
                    </tr>
                  ) : (
                    sessions.map((x) => (
                      <tr key={x.id}>
                        <td className="font-medium">
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                            <span>{x.user_agent}</span>
                            {x.current && (
                              <Badge tone="positive" className="whitespace-nowrap">
                                This device
                              </Badge>
                            )}
                            {x.scope !== "full" && (
                              <span className="text-2xs font-normal text-ink-muted">
                                recovery sign-in
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="font-mono text-xs">{formatIst(x.created_at)}</td>
                        <td className="font-mono text-xs">{formatIst(x.last_seen_at)}</td>
                        <td className="font-mono text-xs">{formatIstDate(x.expires_at)}</td>
                        <td>
                          {x.current ? (
                            <span className="text-xs text-ink-muted">—</span>
                          ) : (
                            <Button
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
                              variant="linkDanger"
                              size="sm"
                            >
                              Sign out
                            </Button>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollArea>
          </div>
  );
