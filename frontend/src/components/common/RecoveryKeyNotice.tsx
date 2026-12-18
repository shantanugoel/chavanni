import { Check, Copy, ShieldCheck } from "lucide-react";
import React, { useEffect, useRef, useState } from "react";

export interface RecoveryKeyNoticeProps {
  recoveryKey: string;
  title: string;
  description?: string;
  onDismiss?: () => void;
  dismissLabel?: string;
  className?: string;
  /** Heading level matching the surrounding page (Security tab uses h2 directly under page h1). */
  titleLevel?: "h2" | "h3";
}

/**
 * One-time recovery key panel, shared by Settings' manual key creation and the initial key
 * returned when the first passkey is registered. The key lives only in component props/state.
 */
export const RecoveryKeyNotice: React.FC<RecoveryKeyNoticeProps> = ({
  recoveryKey,
  title,
  description,
  onDismiss,
  dismissLabel = "I have saved it",
  className = "",
  titleLevel = "h3",
}) => {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const Heading = titleLevel;

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
    };
  }, []);

  useEffect(() => {
    setCopied(false);
    setCopyFailed(false);
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, [recoveryKey]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(recoveryKey);
      setCopied(true);
      setCopyFailed(false);
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable on plain HTTP; tell the user to copy by hand.
      setCopied(false);
      setCopyFailed(true);
    }
  };

  return (
    <section
      aria-label="Recovery key"
      className={`p-4 rounded-[8px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] space-y-3 ${className}`.trim()}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <Heading className="flex items-start gap-2 text-[13px] font-semibold text-[var(--cv-gain)]">
            <ShieldCheck className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
            <span>{title}</span>
          </Heading>
          {description && (
            <p className="text-[12px] leading-relaxed text-[var(--cv-ink-muted)]">{description}</p>
          )}
        </div>
        {onDismiss && (
          <button
            type="button"
            onClick={onDismiss}
            className="shrink-0 px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold text-[var(--cv-ink)] hover:border-[var(--cv-accent)]"
          >
            {dismissLabel}
          </button>
        )}
      </div>
      <div className="flex flex-col sm:flex-row sm:items-stretch gap-2">
        <div className="min-w-0 flex-1 font-mono-code text-[14px] p-2.5 rounded-[5px] bg-[var(--cv-surface-raised)] border border-[var(--cv-rule)] select-all break-all text-center sm:text-left">
          {recoveryKey}
        </div>
        <button
          type="button"
          aria-label={copied ? "Copied recovery key" : "Copy recovery key"}
          onClick={handleCopy}
          className="shrink-0 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-gain)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold text-[var(--cv-ink)] hover:border-[var(--cv-accent)]"
        >
          {copied ? (
            <>
              <Check className="w-3.5 h-3.5 text-[var(--cv-gain)]" aria-hidden="true" />
              <span>Copied recovery key</span>
            </>
          ) : (
            <>
              <Copy className="w-3.5 h-3.5" aria-hidden="true" />
              <span>Copy recovery key</span>
            </>
          )}
        </button>
      </div>
      <span className="sr-only" aria-live="polite">
        {copied
          ? "Copied recovery key"
          : copyFailed
          ? "Could not copy automatically. Select the recovery key and copy it by hand."
          : ""}
      </span>
      {copyFailed && (
        <p role="status" className="text-[11px] text-[var(--cv-warning)]">
          Couldn&apos;t copy automatically — select the key and copy it by hand.
        </p>
      )}
    </section>
  );
};
