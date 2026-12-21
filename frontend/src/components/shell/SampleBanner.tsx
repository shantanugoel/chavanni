import React from "react";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";

/** Stays on every page while the made-up sample ledger is open. */
export const SampleBanner: React.FC<{ onLeave?: () => void | Promise<void> }> = ({ onLeave }) => (
  <div
    role="status"
    aria-label="Sample data"
    className="flex items-center justify-between gap-2 border-y border-warning/25 bg-warning-soft px-3 py-1.5 text-xs text-ink sm:px-4"
  >
    <div className="flex min-w-0 flex-1 items-center gap-2.5">
      <Badge tone="warning" className="shrink-0">
        Sample data
      </Badge>
      <span className="hidden text-ink-muted sm:inline">
        Made-up numbers. Your ledger is unchanged; feeds do not run.
      </span>
      <span className="truncate text-ink-muted sm:hidden">
        Made-up numbers · your ledger is unchanged
      </span>
    </div>
    <Button
      title="Leave sample data and delete the sample database"
      onClick={() => void onLeave?.()}
      className="shrink-0"
    >
      Leave
    </Button>
  </div>
);
