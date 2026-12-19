import { Check, Copy } from "lucide-react";
import React from "react";

export const SettingsMcpConfig: React.FC<{
  httpConfigSnippet: string;
  stdioConfigSnippet: string;
  copiedKey: string | null;
  copyFailedKey: string | null;
  copyText: (key: string, text: string) => Promise<void>;
}> = ({ httpConfigSnippet, stdioConfigSnippet, copiedKey, copyFailedKey, copyText }) => (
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
              <pre className="p-4 font-mono-code text-[11.5px] overflow-x-auto" tabIndex={0}>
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
              <pre className="p-4 font-mono-code text-[11.5px] overflow-x-auto" tabIndex={0}>
                {stdioConfigSnippet}
              </pre>
            </div>
          </div>
  );
