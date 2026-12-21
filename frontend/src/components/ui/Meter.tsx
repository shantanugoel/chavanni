import React from "react";
import { cx } from "./cx";

export const Swatch: React.FC<{ color: string }> = ({ color }) => (
  <span aria-hidden="true" className="size-2.5 shrink-0 rounded-2xs" style={{ backgroundColor: color }} />
);

/** Decorative share bar. The number it shows must also be written beside it. */
export const Meter: React.FC<{ percent: number; color?: string; size?: "sm" | "lg" }> = ({
  percent,
  color = "var(--cv-brand)",
  size = "sm",
}) => (
  <div
    aria-hidden="true"
    className={cx("overflow-hidden bg-track", size === "lg" ? "h-3.5 rounded-2xs" : "h-1.5 rounded-full")}
  >
    <div
      className={size === "lg" ? "h-full rounded-2xs" : "h-full rounded-full"}
      style={{ width: `${Math.min(100, percent > 0 ? Math.max(1, percent) : 0)}%`, backgroundColor: color }}
    />
  </div>
);
