import { AlertTriangle, Play } from "lucide-react";
import React from "react";
import { lastCheckedLabel, pricesAsOfLabel } from "../../lib/istDate";
import type { FreshnessChipDto, InboxSubTab } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";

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
          className="p-3.5 rounded-[8px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] space-y-2"
        >
          <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--cv-warning)]">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>
              {staleChips.length} source{staleChips.length === 1 ? "" : "s"} need attention
            </span>
          </div>
          <ul className="space-y-1.5 text-[12px]">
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
                  className="flex flex-wrap items-center justify-between gap-2 text-[var(--cv-ink)]"
                >
                  <span>
                    <strong className="font-semibold">{chip.label}</strong> ({ageLabel}) —{" "}
                    {isFeed
                      ? "Run feed sync to fetch latest prices."
                      : "Upload an updated statement below to refresh."}
                  </span>
                  {isFeed ? (
                    <button
                      type="button"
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
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[5px] border border-[var(--cv-warning)] bg-[var(--cv-surface-raised)] text-[11px] font-semibold text-[var(--cv-ink)] hover:border-[var(--cv-accent)] disabled:opacity-50"
                    >
                      <Play className="w-3 h-3" />
                      <span>{runningJob === chip.source_kind ? "Syncing…" : "Sync now"}</span>
                    </button>
                  ) : (
                    subTab !== "upload" && (
                      <button
                        type="button"
                        onClick={() => setSubTab("upload")}
                        className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                      >
                        Go to upload →
                      </button>
                    )
                  )}
                </li>
              );
            })}
          </ul>
        </div>
  );
};
