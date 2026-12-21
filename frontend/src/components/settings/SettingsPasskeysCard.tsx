import React from "react";
import type { components } from "../../api/schema";
import { formatIst, formatIstDate } from "../../lib/istDate";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";
import { KeyIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type PasskeyDto = components["schemas"]["PasskeyDto"];

export const SettingsPasskeysCard: React.FC<{
  passkeys: PasskeyDto[];
  busy: boolean;
  passkeyLabel: string;
  setPasskeyLabel: React.Dispatch<React.SetStateAction<string>>;
  handleRegisterExtraPasskey: () => Promise<void>;
  confirmPasskeyId: number | null;
  setConfirmPasskeyId: React.Dispatch<React.SetStateAction<number | null>>;
  onDeletePasskey: (id: number) => Promise<number>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({
  passkeys,
  busy,
  passkeyLabel,
  setPasskeyLabel,
  handleRegisterExtraPasskey,
  confirmPasskeyId,
  setConfirmPasskeyId,
  onDeletePasskey,
  setErrMsg,
  setStatusMsg,
}) => (
          <div className="cv-card p-5 space-y-3">
            <h2 className="text-md font-medium flex items-center gap-1.5">
              <KeyIcon className="w-4 h-4 text-accent" />
              <span>Registered Passkeys</span>
            </h2>

            <div className="flex flex-wrap items-center gap-2">
              <Input
                type="text"
                value={passkeyLabel}
                onChange={(e) => setPasskeyLabel(e.target.value)}
                aria-label="Passkey label"
                placeholder="Passkey label"
                fieldSize="md"
                className="min-w-[12rem] flex-1"
              />
              <Button
                disabled={busy}
                onClick={handleRegisterExtraPasskey}
                variant="primary"
                size="md"
              >
                Register new passkey
              </Button>
            </div>

            <ScrollArea label="Registered passkeys">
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
                      <td colSpan={4} className="text-center py-4 text-ink-muted">
                        No passkeys registered yet. Register one above to sign in on this device.
                      </td>
                    </tr>
                  ) : (
                    passkeys.map((pk) => (
                      <React.Fragment key={pk.id}>
                        <tr>
                          <td className="font-medium">{pk.label}</td>
                          <td className="font-mono text-xs whitespace-nowrap">
                            {formatIstDate(pk.created_at)}
                          </td>
                          <td className="font-mono text-xs whitespace-nowrap">
                            {pk.last_used_at ? formatIst(pk.last_used_at) : "—"}
                          </td>
                          <td>
                            {confirmPasskeyId === pk.id ? (
                              <span className="text-xs text-ink-muted">
                                Confirming…
                              </span>
                            ) : (
                              <Button
                                aria-label={`Remove passkey ${pk.label}, created ${formatIst(pk.created_at, { seconds: true })}`}
                                onClick={() => setConfirmPasskeyId(pk.id)}
                                variant="linkDanger"
                                size="sm"
                              >
                                Remove
                              </Button>
                            )}
                          </td>
                        </tr>
                        {confirmPasskeyId === pk.id && (
                          <tr>
                            <td colSpan={4} className="bg-surface-sunken">
                              <div className="sticky left-3 flex max-w-[calc(100vw-92px)] flex-wrap items-center gap-2 text-xs lg:max-w-[calc(50vw-180px)]">
                                <span className="min-w-0 break-words text-ink-muted">
                                  Remove passkey &ldquo;{pk.label}&rdquo;? Also signs out every
                                  other device.
                                </span>
                                <Button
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
                                  variant="danger"
                                  size="xs"
                                >
                                  Remove
                                </Button>
                                <Button
                                  onClick={() => setConfirmPasskeyId(null)}
                                  variant="secondary"
                                  size="xs"
                                >
                                  Cancel
                                </Button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollArea>
          </div>
  );
