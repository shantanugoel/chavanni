import React from "react";
import { cx } from "./cx";

export type BadgeTone = "neutral" | "accent" | "positive" | "negative" | "warning";

const TONES: Record<BadgeTone, string> = {
  neutral: "border-rule bg-hover text-ink-body",
  accent: "border-accent/20 bg-accent-soft text-accent",
  positive: "border-gain/20 bg-gain-soft text-gain",
  negative: "border-loss/20 bg-loss-soft text-loss",
  warning: "border-warning/25 bg-warning-soft text-warning",
};

export interface BadgeProps extends React.ComponentProps<"span"> {
  tone?: BadgeTone;
  /** For codes such as a tax section, set in the mono typeface. */
  mono?: boolean;
}

/** Status pill. Always carries words, so the tone is never the only signal. */
export const Badge: React.FC<BadgeProps> = ({
  tone = "neutral",
  mono = false,
  className,
  ...rest
}) => (
  <span
    className={cx(
      "inline-flex min-h-5 items-center gap-1 rounded-full border px-2 text-2xs font-medium",
      TONES[tone],
      mono && "font-mono",
      className
    )}
    {...rest}
  />
);
