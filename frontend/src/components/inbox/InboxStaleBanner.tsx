import React from "react";
import { lastCheckedLabel, pricesAsOfLabel } from "../../lib/istDate";
import type { FreshnessChipDto, InboxSubTab } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { Button } from "../ui/Button";
import { AlertIcon, PlayIcon } from "../ui/icons";

export const InboxStaleBanner: React.FC<{
  staleChips: FreshnessChipDto[];
  subTab: InboxSubTab;
  setSubTab: (next: InboxSubTab) => void;
  onRunJob: (jobName: string) => Promise<void>;
  s: InboxImportState;
  sampleMode?: boolean;
}> = ({ staleChips, subTab, setSubTab, onRunJob, s, sampleMode = false }) => {
  const { setError, runningJob, setRunningJob } = s;
  if (staleChips.length === 0) return null;
  return (
        <div
          role="status"
          className="p-3.5 rounded-md border border-warning/60 bg-warning-soft space-y-2"
        >
          <div className="flex items-center gap-2 text-sm font-medium text-warning">
            <AlertIcon className="w-4 h-4 shrink-0" />
            <span>
              {staleChips.length} source{staleChips.length === 1 ? "" : "s"} need attention
            </span>
          </div>
          <ul className="space-y-1.5 text-xs">
            {staleChips.map((chip) => {
              const isFeed = chip.source_kind.startsWith("sync-");
              const ageLabel = isFeed
                ? `${pricesAsOfLabel(chip.last_date)}, ${lastCheckedLabel(chip.last_checked_at).toLowerCase()}`
                : chip.age_days !== null
                  ? `${chip.age_days}d old`
                  : "never synced";
              return (
                <li
                  key={chip.source_kind}
                  className="flex flex-wrap items-center justify-between gap-2 text-ink"
                >
                  <span>
                    <strong className="font-medium">{chip.label}</strong> ({ageLabel}) —{" "}
                    {isFeed
                      ? "Run feed sync to fetch latest prices."
                      : "Upload an updated statement below to refresh."}
                  </span>
                  {isFeed ? (
                    <Button
                      disabled={runningJob !== null || sampleMode}
                      title={sampleMode ? "Not available with sample data" : undefined}
                      onClick={async () => {
                        setError(null);
                        setRunningJob(chip.source_kind);
                        try {
                          await onRunJob(chip.source_kind);
                        } catch (err) {
                          setError(
                            err instanceof Error ? err.message : `Job ${chip.source_kind} failed`
                          );
                        } finally {
                          setRunningJob(null);
                        }
                      }}
                      variant="secondary"
                      size="sm"
                    >
                      <PlayIcon className="w-3 h-3" />
                      <span>{runningJob === chip.source_kind ? "Syncing…" : "Sync now"}</span>
                    </Button>
                  ) : (
                    subTab !== "upload" && (
                      <Button
                        onClick={() => setSubTab("upload")}
                        variant="link"
                        size="xs"
                      >
                        Go to upload →
                      </Button>
                    )
                  )}
                </li>
              );
            })}
          </ul>
        </div>
  );
};
