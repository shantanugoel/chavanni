import React from "react";
import { cx } from "../ui/cx";

export const EmptyState: React.FC<{
  title: string;
  children: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
}> = ({ title, children, action, className }) => (
  <div
    className={cx(
      "rounded-lg border border-dashed border-rule-strong bg-surface-sunken px-5 py-8 sm:px-8 sm:py-10",
      className
    )}
  >
    <div className="mx-auto max-w-2xl space-y-2.5 text-center">
      <h2 className="text-xl font-semibold text-ink">{title}</h2>
      <div className="text-sm leading-relaxed text-ink-muted">{children}</div>
      {action && <div className="flex flex-wrap items-center justify-center gap-2 pt-2">{action}</div>}
    </div>
  </div>
);
