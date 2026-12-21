import React, { useEffect, useState } from "react";
import { maskPan } from "../../lib/pan";
import { IconButton } from "../ui/IconButton";
import { EyeIcon, EyeOffIcon } from "../ui/icons";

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
  // The last four are already on screen, and tell one PAN's button from another's.
  const toggleLabel = `${shown ? "Hide" : "Reveal"} PAN ending ${pan.slice(-4)}`;
  return (
    <span className={`inline-flex items-center gap-1 ${className || ""}`}>
      <span className="font-mono" role="img" aria-label={shown ? `PAN ${pan}` : "PAN hidden"}>
        {shown ? pan : maskPan(pan)}
      </span>
      {!privacy && (
        <IconButton
          onClick={(e) => {
            e.stopPropagation();
            setRevealed((v) => !v);
          }}
          aria-label={toggleLabel}
          aria-pressed={shown}
          title={toggleLabel}
        >
          {shown ? <EyeOffIcon className="size-3" /> : <EyeIcon className="size-3" />}
        </IconButton>
      )}
    </span>
  );
};
