import React from "react";

export const InboxErrorBanner: React.FC<{ error: string | null }> = ({ error }) =>
  error ? (
    <div
      role="alert"
      className="p-3 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]"
    >
      {error}
    </div>
  ) : null;
