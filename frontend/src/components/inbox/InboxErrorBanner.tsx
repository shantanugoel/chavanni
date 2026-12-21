import React from "react";

export const InboxErrorBanner: React.FC<{ error: string | null }> = ({ error }) =>
  error ? (
    <div
      role="alert"
      className="p-3 rounded-md border border-error bg-error-soft text-error text-sm"
    >
      {error}
    </div>
  ) : null;
