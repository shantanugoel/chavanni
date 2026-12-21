import React from "react";
import type { components } from "../../api/schema";
import { ToggleSwitch } from "../common/ToggleSwitch";
import { DatabaseBackupCard } from "./DatabaseBackupCard";
import { SavedColumnMappingsCard } from "./SavedColumnMappingsCard";
import { FullBackupCard } from "./FullBackupCard";
import { SecondBackupCard } from "./SecondBackupCard";
import { CRON_PRESETS } from "../../lib/cron";
import { formatDayMonth, formatIst, formatIstDate } from "../../lib/istDate";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";
import { ClockIcon, PlayIcon, UndoIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type PreferencesUpdateResponse = components["schemas"]["PreferencesUpdateResponse"];

export const SettingsSystemTab: React.FC<{
  summary: SettingsSummaryResponse | null;
  sampleMode?: boolean;
  prefDraft: Record<string, string>;
  setPrefDraft: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  cronDraft: Record<string, string>;
  setCronDraft: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  schedBusyJob: string | null;
  setSchedBusyJob: React.Dispatch<React.SetStateAction<string | null>>;
  onUpdatePreferences: (prefs: Record<string, string>, confirmBackupSecondDir?: boolean) => Promise<PreferencesUpdateResponse>;
  onUpdateSchedule: (jobName: string, enabled: boolean, cron: string) => Promise<void>;
  onRunJob: (jobName: string) => Promise<void>;
  onRestoreIgnoredInstrument: (instrumentId: number) => Promise<void>;
  onRunBackup: () => Promise<void>;
  onResetNotes: () => Promise<void>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({
  summary,
  sampleMode = false,
  prefDraft,
  setPrefDraft,
  cronDraft,
  setCronDraft,
  schedBusyJob,
  setSchedBusyJob,
  onUpdatePreferences,
  onUpdateSchedule,
  onRunJob,
  onRestoreIgnoredInstrument,
  onRunBackup,
  onResetNotes,
  setErrMsg,
  setStatusMsg,
}) => (
        <div className="space-y-4">
          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-md font-medium flex items-center gap-2">
                  <ClockIcon className="w-4 h-4 text-accent" />
                  <span>Scheduled Sync &amp; Backup Jobs (IST)</span>
                </h2>
                <p className="max-w-prose text-xs text-ink-muted mt-0.5">
                  Toggle automated jobs or customize their 5-field cron schedules (Asia/Kolkata).
                  Changes apply live to <span className="font-mono">chavanni scheduler</span>{" "}
                  (Docker or systemd) with no restart. A run missed while it was stopped is made up
                  once when it starts again.
                  {sampleMode && (
                    <span className="block mt-1 text-ink">
                      Feeds and scheduled jobs do not run with sample data; only the backup job is
                      available.
                    </span>
                  )}
                </p>
              </div>
            </div>

            <ScrollArea label="Scheduled jobs">
              <table className="cv-ledger-table min-w-[760px]">
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Enabled</th>
                    <th>Schedule (IST cron)</th>
                    <th>Next run (IST)</th>
                    <th>Last run</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {(summary?.scheduled_jobs || []).map((job) => {
                    const draft = cronDraft[job.job_name] ?? job.cron;
                    const dirty = draft.trim() !== job.cron;
                    const presetValue = CRON_PRESETS.some((p) => p.value === draft.trim())
                      ? draft.trim()
                      : "__custom__";
                    const isBusy = schedBusyJob === job.job_name;
                    return (
                      <tr key={job.job_name}>
                        <td>
                          <div className="font-medium text-sm">{job.label}</div>
                          <div className="text-2xs text-ink-muted">
                            {job.description}
                          </div>
                        </td>
                        <td>
                          <ToggleSwitch
                            checked={job.enabled}
                            disabled={isBusy}
                            ariaLabel={`Toggle ${job.label}`}
                            label={job.enabled ? "On" : "Paused"}
                            onChange={async (next) => {
                              setSchedBusyJob(job.job_name);
                              setErrMsg(null);
                              setStatusMsg(null);
                              try {
                                await onUpdateSchedule(job.job_name, next, job.cron);
                                setStatusMsg(
                                  `${job.label} ${next ? "enabled" : "paused"}.`
                                );
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error ? err.message : "Failed to update schedule"
                                );
                              } finally {
                                setSchedBusyJob(null);
                              }
                            }}
                          />
                        </td>
                        <td>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Select
                              aria-label={`Preset schedule for ${job.label}`}
                              value={presetValue}
                              onChange={(e) => {
                                if (e.target.value !== "__custom__") {
                                  setCronDraft({ ...cronDraft, [job.job_name]: e.target.value });
                                }
                              }}
                              fieldSize="sm"
                            >
                              {CRON_PRESETS.map((p) => (
                                <option key={p.value} value={p.value}>
                                  {p.label}
                                </option>
                              ))}
                              <option value="__custom__">Custom cron</option>
                            </Select>
                            <Input
                              type="text"
                              aria-label={`Cron expression for ${job.label}`}
                              value={draft}
                              onChange={(e) =>
                                setCronDraft({ ...cronDraft, [job.job_name]: e.target.value })
                              }
                              fieldSize="sm"
                              mono className="w-32"
                            />
                            {dirty && (
                              <Button
                                disabled={isBusy}
                                onClick={async () => {
                                  setSchedBusyJob(job.job_name);
                                  setErrMsg(null);
                                  setStatusMsg(null);
                                  try {
                                    await onUpdateSchedule(job.job_name, job.enabled, draft);
                                    setStatusMsg(`Saved schedule for ${job.label}.`);
                                  } catch (err) {
                                    setErrMsg(
                                      err instanceof Error
                                        ? err.message
                                        : "Invalid cron expression"
                                    );
                                  } finally {
                                    setSchedBusyJob(null);
                                  }
                                }}
                                variant="primary"
                                size="sm"
                              >
                                Save
                              </Button>
                            )}
                          </div>
                        </td>
                        <td className="font-mono text-xs text-ink-muted whitespace-nowrap">
                          {job.enabled && job.next_run_at
                            ? formatIst(job.next_run_at)
                            : "Paused"}
                        </td>
                        <td>
                          {job.last_status ? (
                            <div className="space-y-0.5">
                              <Badge
                                tone={job.last_status === "ok"
                                    ? "positive"
                                    : job.last_status === "failed"
                                    ? "negative"
                                    : "neutral"}
                              >
                                {job.last_status}
                              </Badge>
                              {job.last_started_at && (
                                <div className="font-mono text-2xs text-ink-muted">
                                  {formatIst(job.last_started_at)}
                                </div>
                              )}
                              {job.last_data_date && (
                                <div className="text-2xs text-ink-muted">
                                  Data as of {formatDayMonth(job.last_data_date)}
                                </div>
                              )}
                              {job.last_error && (
                                <div
                                  title={job.last_error}
                                  className="text-2xs text-error max-w-[180px] truncate"
                                >
                                  {job.last_error}
                                </div>
                              )}
                            </div>
                          ) : (
                            <span className="text-xs text-ink-muted">Never</span>
                          )}
                        </td>
                        <td>
                          <div className="flex flex-col items-start gap-1">
                            <Button
                              disabled={schedBusyJob !== null || (sampleMode && job.job_name !== "backup")}
                              title={sampleMode && job.job_name !== "backup" ? "Not available with sample data" : undefined}
                              onClick={async () => {
                                setSchedBusyJob(job.job_name);
                                setErrMsg(null);
                                setStatusMsg(null);
                                try {
                                  await onRunJob(job.job_name);
                                  setStatusMsg(`Completed ${job.label}.`);
                                } catch (err) {
                                  setErrMsg(
                                    err instanceof Error ? err.message : `${job.label} failed`
                                  );
                                } finally {
                                  setSchedBusyJob(null);
                                }
                              }}
                              aria-label={`${isBusy ? "Working…" : "Run now"}: ${job.label}`}
                              variant="secondary"
                              size="sm"
                            >
                              <PlayIcon className="w-3 h-3" />
                              <span>{isBusy ? "Working…" : "Run now"}</span>
                            </Button>
                            {sampleMode && job.job_name !== "backup" && (
                              <span className="text-2xs text-ink-muted">Not available with sample data</span>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </ScrollArea>
          </div>

          <div className="cv-card p-5 space-y-3">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1 max-w-2xl">
                <h2 className="text-md font-medium">Per-holding price lookups</h2>
                <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
                  Most feeds download files that are the same for everyone (AMFI NAVs, NSE
                  bhavcopy, index lists, mutual-fund archives), so those servers learn nothing
                  about what you hold. Two history backfills ask about one holding at a time:{" "}
                  <strong>mfapi.in</strong> receives each held fund&apos;s scheme code and{" "}
                  <strong>Yahoo Finance</strong> receives each held stock, ETF or SGB ticker. Turn
                  this off and neither is asked; fund history then comes from the bulk archive
                  only, and stock history fills from daily bhavcopies from now on.
                </p>
              </div>
              <ToggleSwitch
                checked={(summary?.preferences?.per_holding_lookups_enabled ?? "true") !== "false"}
                label={
                  (summary?.preferences?.per_holding_lookups_enabled ?? "true") !== "false"
                    ? "On"
                    : "Off"
                }
                ariaLabel="Per-holding price lookups"
                onChange={async (next) => {
                  setErrMsg(null);
                  try {
                    await onUpdatePreferences({
                      per_holding_lookups_enabled: next ? "true" : "false",
                    });
                    setStatusMsg(
                      next
                        ? "Per-holding lookups turned on."
                        : "Per-holding lookups turned off. No request will name a holding."
                    );
                  } catch (err) {
                    setErrMsg(err instanceof Error ? err.message : "Failed to save setting");
                  }
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="cv-card p-5 space-y-3">
              <h2 className="text-md font-medium">Freshness &amp; Staleness Thresholds (Days)</h2>
              <form
                aria-label="Freshness and staleness thresholds"
                onSubmit={async (e) => {
                  e.preventDefault();
                  setErrMsg(null);
                  try {
                    await onUpdatePreferences({
                      staleness_cas_days: prefDraft.staleness_cas_days || "35",
                      staleness_broker_days: prefDraft.staleness_broker_days || "35",
                      staleness_nav_days: prefDraft.staleness_nav_days || "3",
                      staleness_bhavcopy_days: prefDraft.staleness_bhavcopy_days || "4",
                    });
                    setStatusMsg("Staleness thresholds updated.");
                  } catch (err) {
                    setErrMsg(err instanceof Error ? err.message : "Failed to save thresholds");
                  }
                }}
                className="grid grid-cols-2 gap-3 text-sm"
              >
                {(
                  [
                    ["staleness_cas_days", "CAS statements (days)"],
                    ["staleness_broker_days", "Broker & depository statements (days)"],
                    ["staleness_nav_days", "AMFI NAV feed (days)"],
                    ["staleness_bhavcopy_days", "NSE Bhavcopy (days)"],
                  ] as const
                ).map(([k, lbl]) => (
                  <label key={k} className="block">
                    <span className="text-xs text-ink-muted">{lbl}</span>
                    <Input
                      type="number"
                      inputMode="numeric"
                      min={1}
                      max={3650}
                      value={prefDraft[k] ?? "35"}
                      onChange={(e) => setPrefDraft({ ...prefDraft, [k]: e.target.value })}
                      fieldSize="md"
                      className="mt-1 w-full"
                    />
                  </label>
                ))}
                <div className="col-span-2 flex flex-wrap items-center gap-2">
                  <Button
                    type="submit"
                    variant="primary"
                    size="md"
                  >
                    Save thresholds
                  </Button>
                  <Button
                    onClick={async () => {
                      setErrMsg(null);
                      try {
                        await onResetNotes();
                        setStatusMsg("Dismissed/snoozed margin notes restored.");
                      } catch (err) {
                        setErrMsg(err instanceof Error ? err.message : "Failed to restore notes");
                      }
                    }}
                    variant="secondary"
                    size="md"
                  >
                    <UndoIcon className="w-3.5 h-3.5" />
                    <span>Restore margin notes ({summary?.dismissed_notes_count || 0})</span>
                  </Button>
                </div>
              </form>
            </div>

            <DatabaseBackupCard summary={summary} onRunBackup={onRunBackup} />
          </div>

          {sampleMode ? (
            <div className="cv-card p-4 text-sm text-ink-muted">
              A second backup folder is not available with sample data.
            </div>
          ) : (
            <SecondBackupCard summary={summary} onUpdatePreferences={onUpdatePreferences} />
          )}
          <FullBackupCard summary={summary} />
          <SavedColumnMappingsCard onMessage={(m) => setStatusMsg(m)} />

          <div className="cv-card p-5 space-y-3">
            <div>
              <h2 className="text-md font-medium">
                Ignored Instruments (Skipped on Future Imports)
              </h2>
              <p className="max-w-prose text-xs text-ink-muted mt-0.5">
                Holdings removed with &ldquo;Ignore in future CAS / broker imports&rdquo; are
                automatically skipped when uploading new statements. Restore one here to import it
                again.
              </p>
            </div>
            <ScrollArea label="Ignored instruments">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Instrument</th>
                    <th>ISIN / Ticker</th>
                    <th>Kind</th>
                    <th>Ignored at</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {!summary?.ignored_instruments?.length ? (
                    <tr>
                      <td colSpan={5} className="text-center py-4 text-ink-muted">
                        No ignored instruments. Removing a holding from Holdings lets you ignore it
                        on future imports.
                      </td>
                    </tr>
                  ) : (
                    summary.ignored_instruments.map((inst) => (
                      <tr key={inst.instrument_id}>
                        <td className="font-medium">{inst.name}</td>
                        <td className="font-mono text-xs">
                          {inst.isin || inst.ticker || inst.amfi_code || "—"}
                        </td>
                        <td>{inst.kind}</td>
                        <td className="font-mono text-xs">
                          {inst.ignored_at ? formatIstDate(inst.ignored_at) : "—"}
                        </td>
                        <td>
                          <Button
                            onClick={async () => {
                              setErrMsg(null);
                              setStatusMsg(null);
                              try {
                                await onRestoreIgnoredInstrument(inst.instrument_id);
                                setStatusMsg(
                                  `Restored '${inst.name}' — future statements will import it again.`
                                );
                              } catch (err) {
                                setErrMsg(
                                  err instanceof Error
                                    ? err.message
                                    : "Failed to restore instrument"
                                );
                              }
                            }}
                            variant="secondary"
                            size="sm"
                          >
                            <UndoIcon className="w-3 h-3" />
                            <span>Restore</span>
                          </Button>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollArea>
          </div>
        </div>
  );
