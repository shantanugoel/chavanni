import React, { useState } from "react";
import type { components } from "../../api/schema";
import { lastCheckedLabel, pricesAsOfLabel } from "../../lib/istDate";
import type { OverviewNavigate } from "../../lib/overview";
import { Button } from "../ui/Button";
import { AlertIcon, ChevronDownIcon, ChevronUpIcon } from "../ui/icons";

export const OverviewFreshness: React.FC<{
  data: components["schemas"]["OverviewResponse"];
  onNavigate: OverviewNavigate;
}> = ({ data, onNavigate }) => {
  const [freshnessExpanded, setFreshnessExpanded] = useState(false);
  const staleChips = data.freshness_chips.filter((c) => c.stale);
  const freshCount = data.freshness_chips.length - staleChips.length;
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
        <Button
          onClick={() => setFreshnessExpanded((v) => !v)}
          aria-expanded={freshnessExpanded}
          variant="linkMuted"
        >
          <span>
            {staleChips.length === 0
              ? `All ${data.freshness_chips.length} feeds fresh`
              : `${freshCount}/${data.freshness_chips.length} feeds fresh`}
          </span>
          {freshnessExpanded ? (
            <ChevronUpIcon className="w-3 h-3" />
          ) : (
            <ChevronDownIcon className="w-3 h-3" />
          )}
        </Button>

        {staleChips.map((chip) => (
          <button
            key={chip.source_kind}
            type="button"
            onClick={() =>
              onNavigate("inbox", {
                inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
              })
            }
            className="inline-flex items-center gap-1.5 min-h-[24px] py-1 text-left text-warning text-xs font-medium hover:underline underline-offset-2"
          >
            <AlertIcon className="w-3 h-3 shrink-0" />
            <span>
              {chip.source_kind.startsWith("sync-")
                ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days} days old` : "never"}`}{" "}
              · Update →
            </span>
          </button>
        ))}
      </div>

      {freshnessExpanded && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 rounded-md border border-rule bg-surface-sunken px-3 py-2.5 text-xs">
          {data.freshness_chips.map((chip) => (
            <button
              key={chip.source_kind}
              type="button"
              onClick={() =>
                onNavigate("inbox", {
                  inboxTab: chip.source_kind.startsWith("sync-") ? "jobs" : "upload",
                  inboxJob: chip.source_kind.startsWith("sync-") ? chip.source_kind : null,
                })
              }
              className={`inline-flex items-center gap-1.5 text-left ${
                chip.stale
                  ? "text-warning font-medium"
                  : "text-ink-muted hover:text-ink"
              }`}
            >
              {chip.stale ? (
                <AlertIcon className="w-3 h-3" />
              ) : (
                <span className="size-2 rounded-full bg-gain" aria-hidden="true" />
              )}
              <span>
                {chip.source_kind.startsWith("sync-")
                  ? `${chip.label} · ${pricesAsOfLabel(chip.last_date)} · ${lastCheckedLabel(chip.last_checked_at)}`
                  : `${chip.label} · ${chip.age_days !== null ? `${chip.age_days} days` : "never"}`}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
};
