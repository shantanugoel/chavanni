import React, { useEffect, useRef } from "react";
import { jobScheduleText } from "../../lib/cron";
import { formatIst } from "../../lib/istDate";
import { JOB_LIST, type JobRunDto, type ScheduledJobDto } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { InboxErrorBanner } from "./InboxErrorBanner";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { cx } from "../ui/cx";
import { PlayIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

export const InboxJobsTab: React.FC<{
  s: InboxImportState;
  jobs: JobRunDto[];
  scheduledJobs: ScheduledJobDto[];
  sampleMode?: boolean;
  focusJob?: string | null;
  onNavigateSettings?: () => void;
  onRunJob: (jobName: string) => Promise<void>;
}> = ({
  s,
  jobs,
  scheduledJobs,
  sampleMode = false,
  focusJob = null,
  onNavigateSettings,
  onRunJob,
}) => {
  const { error, setError, runningJob, setRunningJob } = s;
  const scheduledByName = new Map(scheduledJobs.map((j) => [j.job_name, j]));
  const focusedJob = focusJob ? JOB_LIST.find((j) => j.name === focusJob) : undefined;
  const jobRefs = useRef<Record<string, HTMLDivElement | null>>({});
  useEffect(() => {
    if (!focusJob) return;
    const el = jobRefs.current[focusJob];
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [focusJob]);
  return (
    <div className="space-y-4">
      <InboxErrorBanner error={error} />
          <div className="cv-card p-3 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
            <span>
              Want to pause or customize recurring schedules? Configure cron timers live without
              restarting.
            </span>
            {onNavigateSettings && (
              <Button
                onClick={onNavigateSettings}
                variant="link"
                size="sm"
              >
                Configure schedules in Settings →
              </Button>
            )}
          </div>
          {focusedJob && (
            <div
              role="status"
              className="rounded-md border border-accent/50 bg-accent-soft px-3 py-2 text-xs text-ink leading-relaxed"
            >
              Run <strong>{focusedJob.label}</strong> below to fix the
              item you opened.
            </div>
          )}
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {JOB_LIST.map((j) => {
              const sched = scheduledByName.get(j.name);
              const schedule = j.onDemand
                ? "On demand"
                : sched
                ? jobScheduleText(sched.enabled, sched.cron)
                : "Schedule unavailable";
              return (
                <div
                  key={j.name}
                  ref={(el) => {
                    jobRefs.current[j.name] = el;
                  }}
                  data-job={j.name}
                  className={cx(
                    "cv-card p-4 flex flex-col justify-between gap-3",
                    focusJob === j.name && "border-accent ring-2 ring-accent/30"
                  )}
                >
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <div className="font-medium text-sm">{j.label}</div>
                      {focusJob === j.name && <Badge tone="accent">Needed for this fix</Badge>}
                    </div>
                    <div className="text-xs text-ink-muted mt-0.5">
                      Schedule: {schedule} · Zero API cost
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      disabled={runningJob !== null || (sampleMode && j.name !== "backup")}
                      title={sampleMode && j.name !== "backup" ? "Not available with sample data" : undefined}
                      onClick={async () => {
                        setError(null);
                        setRunningJob(j.name);
                        try {
                          await onRunJob(j.name);
                        } catch (err) {
                          const message =
                            err instanceof Error ? err.message : `Job ${j.name} failed`;
                          setError(
                            message.toLowerCase().includes("already running")
                              ? "That job is already running in the background. Wait for it to finish, then refresh."
                              : message
                          );
                        } finally {
                          setRunningJob(null);
                        }
                      }}
                      aria-label={`${runningJob === j.name ? "Running…" : "Run now"}: ${j.label}`}
                      variant="secondary"
                      size="sm"
                      className="self-start"
                    >
                      <PlayIcon className="w-3 h-3" />
                      <span>{runningJob === j.name ? "Running…" : "Run now"}</span>
                    </Button>
                    {sampleMode && j.name !== "backup" && (
                      <span className="text-2xs text-ink-muted">Not available with sample data</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <section className="space-y-2">
            <h2 className="text-md font-medium">Recent job runs</h2>
            {jobs.length === 0 ? (
              <div className="cv-card p-5 text-center text-sm text-ink-muted leading-relaxed">
                No sync or backup runs yet. Use Run now above, or let the scheduler run them at the
                times set in Settings.
              </div>
            ) : (
            <ScrollArea label="Recent job runs" frame="card">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Status</th>
                    <th>Started</th>
                    <th>Summary / Error</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((r) => (
                    <tr key={r.id}>
                      <td className="font-mono font-medium">{r.job_name}</td>
                      <td>
                        <Badge
                          tone={r.status === "ok"
                              ? "positive"
                              : r.status === "failed"
                              ? "negative"
                              : "neutral"}
                        >
                          {r.status}
                        </Badge>
                      </td>
                      <td className="font-mono text-xs whitespace-nowrap">
                        {formatIst(r.started_at, { seconds: true })}
                      </td>
                      <td className="font-mono text-2xs text-ink-muted max-w-[360px] truncate">
                        {r.error || r.summary}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollArea>
            )}
          </section>
    </div>
  );
};
