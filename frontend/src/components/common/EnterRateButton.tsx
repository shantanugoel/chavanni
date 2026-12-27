import React, { useContext } from "react";
import type { components } from "../../api/schema";
import { rateLink } from "../../lib/holdingsPanel";
import { Button } from "../ui";
import { QualityUiContext } from "./QualityBadge";

/** The way to the exchange rate a row is waiting on; nothing when it waits on none. */
export const EnterRateButton: React.FC<{
  quality: components["schemas"]["QualityDto"] | null | undefined;
  variant?: "link" | "secondary";
}> = ({ quality, variant = "link" }) => {
  const ui = useContext(QualityUiContext);
  const link = rateLink(quality);
  if (!link) return null;
  return (
    <Button
      variant={variant}
      size="sm"
      className={variant === "link" ? "max-w-24 text-right leading-tight" : undefined}
      onClick={() => ui.navigate?.(link.path)}
    >
      {/* Wraps, so a narrow table column isn't pushed into breaking the badge beside it mid-word.
          In its own element, as some themes cut plain button text to one line. */}
      <span className={variant === "link" ? "whitespace-normal" : undefined}>{link.label}</span>
    </Button>
  );
};
