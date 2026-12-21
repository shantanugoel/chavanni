import React from "react";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";
import { ScrollArea } from "../ui/ScrollArea";

export const SettingsSecretsCard: React.FC<{
  secretNames: string[];
  secretName: string;
  setSecretName: React.Dispatch<React.SetStateAction<string>>;
  secretVal: string;
  setSecretVal: React.Dispatch<React.SetStateAction<string>>;
  onSaveSecret: (name: string, value: string) => Promise<void>;
  onDeleteSecret: (name: string) => Promise<void>;
  confirmSecretName: string | null;
  setConfirmSecretName: React.Dispatch<React.SetStateAction<string | null>>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({
  secretNames,
  secretName,
  setSecretName,
  secretVal,
  setSecretVal,
  onSaveSecret,
  onDeleteSecret,
  confirmSecretName,
  setConfirmSecretName,
  setErrMsg,
  setStatusMsg,
}) => (
          <div className="cv-card p-5 space-y-3">
            <h2 className="text-md font-medium">
              Encrypted Secrets &amp; CAS PDF Passwords
            </h2>
            <p className="max-w-prose text-xs text-ink-muted">
              Secrets prefixed with <span className="font-mono">cas_password</span> are tried
              automatically when uploading password-protected CAMS/KFintech/NSDL/CDSL CAS PDFs.
            </p>
            <form
              aria-label="Save an encrypted secret"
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
                <Input
                  required
                  value={secretName}
                  onChange={(e) => setSecretName(e.target.value)}
                  aria-label="Secret name"
                  placeholder="cas_password_aarav"
                  fieldSize="md"
                  mono
                />
                <Input
                  required
                  type="password"
                  autoComplete="off"
                  value={secretVal}
                  onChange={(e) => setSecretVal(e.target.value)}
                  aria-label="Secret value"
                  placeholder="Secret / CAS password"
                  fieldSize="md"
                />
              </div>
              <Button
                type="submit"
                variant="secondary"
                size="md"
              >
                Save encrypted secret
              </Button>
            </form>

            <ScrollArea label="Saved secrets">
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
                      <td colSpan={2} className="text-center py-4 text-ink-muted">
                        No encrypted secrets stored.
                      </td>
                    </tr>
                  ) : (
                    secretNames.map((n) => (
                      <tr key={n}>
                        <td className="font-mono font-medium">{n}</td>
                        <td>
                          {confirmSecretName === n ? (
                            <span className="inline-flex items-center gap-1.5 text-2xs">
                              <Button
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
                                variant="danger"
                                size="xs"
                              >
                                Delete
                              </Button>
                              <Button
                                onClick={() => setConfirmSecretName(null)}
                                variant="secondary"
                                size="xs"
                              >
                                Cancel
                              </Button>
                            </span>
                          ) : (
                            <Button
                              onClick={() => setConfirmSecretName(n)}
                              variant="linkDanger"
                              size="sm"
                            >
                              Delete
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
