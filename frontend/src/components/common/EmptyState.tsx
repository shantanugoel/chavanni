import React from "react";

export const EmptyState: React.FC<{
  title: string;
  children: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
}> = ({ title, children, action, className = "" }) => (
  <div className={`cv-card p-5 sm:p-6 space-y-2.5 ${className}`}>
    <h2 className="font-serif-display text-[21px] leading-tight text-[var(--cv-ink)]">
      {title}
    </h2>
    <div className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed max-w-2xl">
      {children}
    </div>
    {action && <div className="pt-1 flex flex-wrap items-center gap-2">{action}</div>}
  </div>
);
