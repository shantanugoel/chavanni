import { AlertTriangle, CheckCircle2, ChevronDown, ChevronUp } from "lucide-react";
import React, { useState } from "react";
import type { components } from "../../api/schema";
import { lastCheckedLabel, pricesAsOfLabel } from "../../lib/istDate";
import type { OverviewNavigate } from "../../lib/overview";

export const OverviewFreshness: React.FC<{
  data: components["schemas"]["OverviewResponse"];
  onNavigate: OverviewNavigate;
}> = ({ data, onNavigate }) => {
  const [freshnessExpanded, setFreshnessExpanded] = useState(false);
  const staleChips = data.freshness_chips.filter((c) => c.stale);
  const freshCount = data.freshness_chips.length - staleChips.length;
  return (
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setFreshnessExpanded((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
          >
            <CheckCircle2 className="w-3.5 h-3.5 text-[var(--cv-gain)]" />
            <span>
              {staleChips.length === 0
                ? `All ${data.freshness_chips.length} data sources fresh`
                : `${freshCount} of ${data.freshness_chips.length} sources fresh`}
            </span>
            {freshnessExpanded ? (
              <ChevronUp className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </button>

          {staleChips.map((chip) => (
            <button
              key={chip.source_kind}
              type="button"
              onClick={() =>
                onNavigate("inbox", {
                  inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
                })
              }
              className="inline-flex items-center gap-1.5 text-left px-2.5 py-1 rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[12px] font-semibold hover:border-[var(--cv-warning)]"
            >
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              <span>
                {chip.source_kind.startsWith("sync-")
                  ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                  : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days}d old` : "never"}`}{" "}
                · Update →
              </span>
            </button>
          ))}
        </div>

        {freshnessExpanded && (
          <div className="flex flex-wrap items-center gap-2 p-2.5 rounded-[8px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]">
            {data.freshness_chips.map((chip) => (
              <button
                key={chip.source_kind}
                type="button"
                onClick={() =>
                  onNavigate("inbox", {
                    inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
                  })
                }
                className={`inline-flex items-center gap-1.5 text-left px-2.5 py-1 rounded-[5px] border text-[12px] ${
                  chip.stale
                    ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] font-semibold"
                    : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                }`}
              >
                {chip.stale ? (
                  <AlertTriangle className="w-3 h-3" />
                ) : (
                  <CheckCircle2 className="w-3 h-3 text-[var(--cv-gain)]" />
                )}
                <span>
                  {chip.source_kind.startsWith("sync-")
                    ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                    : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days} d` : "never"}`}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
  );
};
