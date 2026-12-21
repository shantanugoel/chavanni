import React from "react";
import { cx } from "./cx";

export interface CardHeaderProps {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  as?: "h2" | "h3";
  className?: string;
}

export const CardHeader: React.FC<CardHeaderProps> = ({
  title,
  description,
  actions,
  as: Heading = "h3",
  className,
}) => (
  <div className={cx("flex flex-wrap items-start justify-between gap-x-3 gap-y-2", className)}>
    <div className="min-w-0">
      <Heading className="flex items-center gap-1.5 text-base font-medium text-ink">{title}</Heading>
      {description && <p className="mt-0.5 max-w-prose text-xs text-ink-muted">{description}</p>}
    </div>
    {actions && <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">{actions}</div>}
  </div>
);
