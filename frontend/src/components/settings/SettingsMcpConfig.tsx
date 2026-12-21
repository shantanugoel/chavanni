import React from "react";
import { Button } from "../ui/Button";
import { CheckIcon, CopyIcon } from "../ui/icons";

export const SettingsMcpConfig: React.FC<{
  httpConfigSnippet: string;
  stdioConfigSnippet: string;
  copiedKey: string | null;
  copyFailedKey: string | null;
  copyText: (key: string, text: string) => Promise<void>;
}> = ({ httpConfigSnippet, stdioConfigSnippet, copiedKey, copyFailedKey, copyText }) => (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="cv-card overflow-hidden">
              <div className="px-4 py-2.5 border-b border-rule bg-surface flex items-center justify-between gap-3">
                <h3 className="text-sm font-medium">
                  Remote Client Config (Streamable HTTP)
                </h3>
                <Button
                  onClick={() => copyText("http_cfg", httpConfigSnippet)}
                  variant="secondary"
                  size="sm"
                >
                  {copiedKey === "http_cfg" ? (
                    <CheckIcon className="w-3 h-3 text-gain" aria-hidden="true" />
                  ) : (
                    <CopyIcon className="w-3 h-3" aria-hidden="true" />
                  )}
                  <span>{copiedKey === "http_cfg" ? "Copied" : "Copy"}</span>
                </Button>
              </div>
              {copyFailedKey === "http_cfg" && (
                <p role="status" className="px-4 pt-2 text-2xs text-warning">
                  Couldn&apos;t copy automatically — select the text and copy it by hand.
                </p>
              )}
              <pre
                className="p-4 font-mono text-xs overflow-x-auto"
                tabIndex={0}
                role="region"
                aria-label="Remote client config"
              >
                <code>{httpConfigSnippet}</code>
              </pre>
            </div>

            <div className="cv-card overflow-hidden">
              <div className="px-4 py-2.5 border-b border-rule bg-surface flex items-center justify-between gap-3">
                <h3 className="text-sm font-medium">Local Client Config (stdio)</h3>
                <Button
                  onClick={() => copyText("stdio_cfg", stdioConfigSnippet)}
                  variant="secondary"
                  size="sm"
                >
                  {copiedKey === "stdio_cfg" ? (
                    <CheckIcon className="w-3 h-3 text-gain" aria-hidden="true" />
                  ) : (
                    <CopyIcon className="w-3 h-3" aria-hidden="true" />
                  )}
                  <span>{copiedKey === "stdio_cfg" ? "Copied" : "Copy"}</span>
                </Button>
              </div>
              {copyFailedKey === "stdio_cfg" && (
                <p role="status" className="px-4 pt-2 text-2xs text-warning">
                  Couldn&apos;t copy automatically — select the text and copy it by hand.
                </p>
              )}
              <pre
                className="p-4 font-mono text-xs overflow-x-auto"
                tabIndex={0}
                role="region"
                aria-label="Local client config"
              >
                <code>{stdioConfigSnippet}</code>
              </pre>
            </div>
          </div>
  );
