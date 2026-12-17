import React, { useEffect, useState } from "react";
import { Eye, EyeOff } from "lucide-react";
import { maskPan } from "../../lib/pan";

export interface PanTextProps {
  pan: string | null | undefined;
  /** Privacy mode always masks, and hides the reveal control. */
  privacy: boolean;
  className?: string;
  /** Text shown when there is no PAN. */
  empty?: string;
}

/**
 * A PAN, masked by default (`••••••234F`), with a button that reveals this one PAN.
 * Turning privacy mode on masks it again.
 */
export const PanText: React.FC<PanTextProps> = ({ pan, privacy, className, empty = "—" }) => {
  const [revealed, setRevealed] = useState(false);

  useEffect(() => {
    if (privacy) setRevealed(false);
  }, [privacy]);

  if (!pan) return <span className={className}>{empty}</span>;

  const shown = revealed && !privacy;
  return (
    <span className={`inline-flex items-center gap-1 ${className || ""}`}>
      <span className="font-mono-code" aria-label={shown ? `PAN ${pan}` : "PAN hidden"}>
        {shown ? pan : maskPan(pan)}
      </span>
      {!privacy && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setRevealed((v) => !v);
          }}
          className="inline-flex items-center justify-center w-5 h-5 rounded-[4px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:bg-[var(--cv-surface-sunken)] cursor-pointer"
          aria-label={shown ? "Hide PAN" : "Reveal PAN"}
          aria-pressed={shown}
          title={shown ? "Hide PAN" : "Reveal PAN"}
        >
          {shown ? <EyeOff size={12} aria-hidden /> : <Eye size={12} aria-hidden />}
        </button>
      )}
    </span>
  );
};
