import React from "react";
import { cx } from "./cx";
import type { IconComponent } from "./icons";

export interface StatCardProps {
  label: React.ReactNode;
  icon?: IconComponent;
  value: React.ReactNode;
  caption?: React.ReactNode;
  className?: string;
}

/** Headline figure: a label strip over an inset well holding the value. */
export const StatCard: React.FC<StatCardProps> = ({ label, icon: Icon, value, caption, className }) => (
  <div
    data-testid="stat-card"
    className={cx(
      "flex min-w-0 flex-col rounded-lg border border-rule bg-surface-sunken p-1 shadow-card",
      className
    )}
  >
    <div className="flex min-h-8 items-center gap-1.5 px-3 text-sm font-medium text-ink-muted [&>svg]:-translate-y-px">
      {Icon && <Icon className="size-3.5 shrink-0" aria-hidden="true" />}
      {label}
    </div>
    <div className="flex-1 rounded-md border border-rule bg-surface-raised px-3.5 py-2.5">
      <div className="text-xl font-medium text-ink [overflow-wrap:anywhere]">{value}</div>
      {caption && <div className="mt-1 text-xs text-ink-muted">{caption}</div>}
    </div>
  </div>
);
