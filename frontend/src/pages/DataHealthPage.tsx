import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  RefreshCw,
  ShieldCheck,
  Upload,
} from "lucide-react";
import React, { useMemo, useState } from "react";
import type { components } from "../api/schema";
import { Money } from "../components/money/Money";
import {
  attentionCountLabel,
  completeHoldingsLabel,
  formatHealthPct,
  groupHealthItems,
  healthItemValueUnknownText,
  unpricedHoldingsLabel,
  type HealthItemLike,
} from "../lib/dataHealth";
import { formatDayMonth, formatIst } from "../lib/istDate";
import { maskQualityText } from "../lib/quality";

type DataHealthResponse = components["schemas"]["DataHealthResponse"];
type DataHealthItemDto = components["schemas"]["DataHealthItemDto"];
type DataHealthSourceDto = components["schemas"]["DataHealthSourceDto"];

export interface DataHealthPageProps {
  data: DataHealthResponse;
  privacy: boolean;
  /** In-app navigation: keeps the person filter and privacy mode. */
  onNavigate: (path: string) => void;
}

const PREVIEW_ITEMS = 3;

function maskText(text: string | null | undefined, privacy: boolean): string {
  if (!text) return "";
  return privacy ? maskQualityText(text, true) : text;
}

function fmtPeriod(start: string | null, end: string | null): string {
  if (start && end) {
    return start === end ? formatDayMonth(start) : `${formatDayMonth(start)} – ${formatDayMonth(end)}`;
  }
  if (end) return `Up to ${formatDayMonth(end)}`;
  if (start) return `From ${formatDayMonth(start)}`;
  return "Dates not stated";
}

function fmtCoverage(source: DataHealthSourceDto): string {
  const periods = source.coverage_periods ?? [];
  if (periods.length === 0) return "Dates not stated";
  return periods.map((p) => fmtPeriod(p.start ?? null, p.end ?? null)).join(", ");
}

function runStatusLabel(status: string | null | undefined): string {
  if (!status) return "Never run";
  if (status === "ok") return "Succeeded";
  if (status === "failed") return "Failed";
  if (status === "running") return "Running";
  return status;
}

function LinkButton({
  path,
  label,
  onNavigate,
}: {
  path: string;
  label: string;
  onNavigate: (path: string) => void;
}) {
  return (
    <a
      href={path}
      onClick={(e) => {
        e.preventDefault();
        onNavigate(path);
      }}
      className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
    >
      <span>{label}</span>
      <span aria-hidden="true">→</span>
    </a>
  );
}

const ItemRow: React.FC<{
  item: DataHealthItemDto;
  privacy: boolean;
  onNavigate: (path: string) => void;
}> = ({ item, privacy, onNavigate }) => (
  <li className="p-3.5 sm:px-4 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
    <div className="min-w-0 space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-[13.5px] text-[var(--cv-ink)] break-words">
          {item.subject}
        </span>
        {item.count > 1 && (
          <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)] text-[10.5px] font-semibold text-[var(--cv-ink-muted)]">
            {item.count} items
          </span>
        )}
      </div>
      {item.account_label && (
        <div className="text-[11.5px] text-[var(--cv-ink-muted)] break-words">
          {maskText(item.account_label, privacy)}
        </div>
      )}
      {item.detail && (
        <div className="text-[12px] text-[var(--cv-ink-muted)] break-words leading-relaxed">
          {maskText(item.detail, privacy)}
        </div>
      )}
      {item.link_path && (
        <div className="pt-0.5">
          <LinkButton
            path={item.link_path}
            label={item.link_label || "Open the fix"}
            onNavigate={onNavigate}
          />
        </div>
      )}
    </div>
    <div className="shrink-0 sm:text-right text-[12.5px] font-semibold whitespace-nowrap">
      {item.value !== null && item.value !== undefined ? (
        <Money value={item.value} privacy={privacy} decimals={2} />
      ) : (
        <span className="text-[11.5px] font-normal text-[var(--cv-ink-muted)]">
          {healthItemValueUnknownText()}
        </span>
      )}
    </div>
  </li>
);

/** Sources, feeds and backup stay visible even when there is nothing to check yet. */
const HealthFacts: React.FC<{
  data: DataHealthResponse;
  privacy: boolean;
  onNavigate: (path: string) => void;
}> = ({ data, privacy, onNavigate }) => {
  const backup = data.backup;
  const damaged = backup.damaged_files ?? [];
  const backupLink = data.pan_id
    ? `/settings?tab=system&pan_id=${data.pan_id}`
    : "/settings?tab=system";
  return (
    <div className="grid grid-cols-1 xl:grid-cols-3 gap-5 items-start">
      {/* Statement sources */}
      <section className="cv-card p-4 sm:p-5 space-y-3 xl:col-span-2">
        <div className="space-y-0.5">
          <h2 className="text-[15px] font-semibold text-[var(--cv-ink)]">Statement sources</h2>
          <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
            Last import, the dates each statement covers, gaps between covered periods and
            whether a new one is due under the limits in Settings.
          </p>
        </div>
        {(data.sources ?? []).length === 0 ? (
          <div className="rounded-[8px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)] p-4 text-[12.5px] text-[var(--cv-ink-muted)]">
            No statements imported yet.
          </div>
        ) : (
          <div className="divide-y divide-[var(--cv-rule)]">
            {(data.sources ?? []).map((source) => (
              <div
                key={`${source.source_kind}:${source.account_id}`}
                className="py-3.5 first:pt-0 last:pb-0 space-y-1.5"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[13px] font-semibold text-[var(--cv-ink)]">
                      {source.source_label}
                    </div>
                    <div className="text-[11.5px] text-[var(--cv-ink-muted)] break-words">
                      {source.account_label}
                    </div>
                  </div>
                  {source.due ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                      <AlertTriangle className="w-3 h-3" />
                      <span>Due now</span>
                    </span>
                  ) : source.limit_days !== null ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-gain)]/45 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[10.5px] font-semibold whitespace-nowrap">
                      <CheckCircle2 className="w-3 h-3" />
                      <span>Up to date</span>
                    </span>
                  ) : (
                    <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)] text-[10.5px] font-semibold text-[var(--cv-ink-muted)] whitespace-nowrap">
                      No renewal limit
                    </span>
                  )}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[12px] text-[var(--cv-ink)]">
                  <div>
                    <span className="text-[var(--cv-ink-muted)]">Last import: </span>
                    {source.last_import_date
                      ? formatDayMonth(source.last_import_date)
                      : "Never"}
                    {source.days_since_import !== null && (
                      <span className="text-[var(--cv-ink-muted)]">
                        {" "}
                        · {source.days_since_import} day
                        {source.days_since_import === 1 ? "" : "s"} ago
                      </span>
                    )}
                    {source.limit_days !== null && (
                      <span className="text-[var(--cv-ink-muted)]">
                        {" "}
                        · {source.limit_days}-day limit
                      </span>
                    )}
                  </div>
                  <div>
                    <span className="text-[var(--cv-ink-muted)]">Covers: </span>
                    {fmtCoverage(source)}
                  </div>
                </div>
                {(source.gaps ?? []).length > 0 && (
                  <div className="rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)]/60 px-2.5 py-1.5 text-[11.5px] text-[var(--cv-warning)] leading-relaxed">
                    <span className="font-semibold">Gap before the next statement: </span>
                    {(source.gaps ?? [])
                      .map(
                        (g) =>
                          `${fmtPeriod(g.start, g.end)} (${g.days} day${g.days === 1 ? "" : "s"})`
                      )
                      .join(", ")}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="space-y-5">
        {/* Feeds */}
        <section className="cv-card p-4 sm:p-5 space-y-3">
          <div className="space-y-0.5">
            <h2 className="text-[15px] font-semibold text-[var(--cv-ink)]">Feeds</h2>
            <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
              The date of the data itself, the latest run and any error.
            </p>
          </div>
          <div className="divide-y divide-[var(--cv-rule)]">
            {(data.feeds ?? []).map((feed) => (
              <div key={feed.job_name} className="py-3 first:pt-0 last:pb-0 space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[13px] font-semibold text-[var(--cv-ink)]">
                    {feed.label}
                  </span>
                  {feed.stale ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                      <AlertTriangle className="w-3 h-3" />
                      <span>{feed.data_date ? "Old" : "No data"}</span>
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-gain)]/45 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[10.5px] font-semibold whitespace-nowrap">
                      <CheckCircle2 className="w-3 h-3" />
                      <span>Fresh</span>
                    </span>
                  )}
                </div>
                <div className="text-[12px] text-[var(--cv-ink)]">
                  <span className="text-[var(--cv-ink-muted)]">Data date: </span>
                  {feed.data_date ? formatDayMonth(feed.data_date) : "No data yet"}
                  {feed.age_days !== null && (
                    <span className="text-[var(--cv-ink-muted)]">
                      {" "}
                      · {feed.age_days} day{feed.age_days === 1 ? "" : "s"} old ·{" "}
                      {feed.limit_days}-day limit
                    </span>
                  )}
                </div>
                <div className="text-[12px] text-[var(--cv-ink)]">
                  <span className="text-[var(--cv-ink-muted)]">Last run: </span>
                  <span
                    className={
                      feed.last_run_status === "failed"
                        ? "font-semibold text-[var(--cv-error)]"
                        : ""
                    }
                  >
                    {runStatusLabel(feed.last_run_status)}
                  </span>
                  {feed.last_run_at && (
                    <span className="text-[var(--cv-ink-muted)]"> · {formatIst(feed.last_run_at)}</span>
                  )}
                </div>
                {feed.last_error && (
                  <div className="rounded-[6px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--cv-error)] break-words leading-relaxed">
                    {maskText(feed.last_error, privacy)}
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>

        {/* Backup */}
        <section className="cv-card p-4 sm:p-5 space-y-3">
          <h2 className="text-[15px] font-semibold text-[var(--cv-ink)]">Last good backup</h2>
          {backup.last_good_date ? (
            <div
              className={`rounded-[8px] border p-3.5 space-y-1 ${
                backup.stale
                  ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60"
                  : "border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-[15px] font-semibold text-[var(--cv-ink)]">
                  {formatDayMonth(backup.last_good_date)}
                </div>
                {backup.stale && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10.5px] font-semibold whitespace-nowrap">
                    <AlertTriangle className="w-3 h-3" />
                    <span>Old</span>
                  </span>
                )}
              </div>
              {backup.stale && backup.limit_days !== null && backup.age_days !== null && (
                <div className="text-[11.5px] text-[var(--cv-warning)]">
                  {backup.age_days} days old; the limit is {backup.limit_days} days.
                </div>
              )}
              <div className="text-[11.5px] text-[var(--cv-ink-muted)] break-words">
                {backup.kind ? `${backup.kind} · ` : ""}
                {backup.file}
              </div>
            </div>
          ) : (
            <div className="rounded-[8px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)]/60 p-3.5 space-y-2 text-[12px] text-[var(--cv-ink)]">
              <div className="flex items-start gap-2">
                <AlertTriangle className="w-3.5 h-3.5 text-[var(--cv-warning)] shrink-0 mt-0.5" />
                <span>No good backup yet. Run one in Settings so the database can be restored.</span>
              </div>
              <LinkButton path={backupLink} label="Open backup settings" onNavigate={onNavigate} />
            </div>
          )}
          {damaged.length > 0 && (
            <div className="rounded-[8px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-3 py-2 text-[11.5px] text-[var(--cv-error)] leading-relaxed break-words">
              <span className="font-semibold">Damaged backup files skipped: </span>
              {damaged.map((f) => f.name).join(", ")}
            </div>
          )}
          {(backup.last_run_status || backup.last_run_at) && (
            <div className="text-[12px] text-[var(--cv-ink)] space-y-1">
              <div>
                <span className="text-[var(--cv-ink-muted)]">Last backup run: </span>
                <span
                  className={
                    backup.last_run_status === "failed"
                      ? "font-semibold text-[var(--cv-error)]"
                      : ""
                  }
                >
                  {runStatusLabel(backup.last_run_status)}
                </span>
                {backup.last_run_at && (
                  <span className="text-[var(--cv-ink-muted)]">
                    {" "}
                    · {formatIst(backup.last_run_at)}
                  </span>
                )}
              </div>
              {backup.last_error && (
                <div className="rounded-[6px] border border-[var(--cv-error)]/50 bg-[var(--cv-error-soft)] px-2.5 py-1.5 text-[11.5px] text-[var(--cv-error)] break-words leading-relaxed">
                  {maskText(backup.last_error, privacy)}
                </div>
              )}
            </div>
          )}
          <div className="flex items-center gap-1.5 text-[11.5px] text-[var(--cv-ink-muted)]">
            <RefreshCw className="w-3 h-3" />
            <span>Backups are checked with the same restore check before they are shown.</span>
          </div>
        </section>
      </div>
    </div>
  );
};

export const DataHealthPage: React.FC<DataHealthPageProps> = ({
  data,
  privacy,
  onNavigate,
}) => {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const groups = useMemo(() => groupHealthItems(data.items as HealthItemLike[]), [data.items]);
  const typedGroups = useMemo(
    () =>
      groups.map((g) => ({
        ...g,
        items: g.items as DataHealthItemDto[],
      })),
    [groups]
  );

  if (data.empty) {
    return (
      <div className="space-y-5">
        <div>
          <h1 className="text-[22px] font-semibold tracking-tight text-[var(--cv-ink)]">
            Data Health
          </h1>
          <p className="text-[13px] text-[var(--cv-ink-muted)]">
            Can you trust these numbers, and what should you fix first?
          </p>
        </div>
        <div className="cv-card p-6 sm:p-8 space-y-3 max-w-3xl">
          <div className="inline-flex items-center gap-2 px-2.5 py-0.5 rounded-full bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold uppercase tracking-wider">
            {data.scope}
          </div>
          <h2 className="font-serif-display text-[26px] leading-tight text-[var(--cv-ink)]">
            Nothing to check yet
          </h2>
          <p className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed max-w-xl">
            There are no holdings or sales in this scope yet. Import a statement or add your first
            holding; once there is portfolio data, this page shows what can be trusted, what needs
            attention, and what to fix first.
          </p>
          <div className="pt-1">
            <a
              href="/inbox?tab=upload"
              onClick={(e) => {
                e.preventDefault();
                onNavigate("/inbox?tab=upload");
              }}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>Import statements</span>
            </a>
          </div>
        </div>
        <HealthFacts data={data} privacy={privacy} onNavigate={onNavigate} />
      </div>
    );
  }

  const pct = formatHealthPct(data.summary.complete_pct);
  const checked = data.summary.checked;
  const sWord = (n: number) => (n === 1 ? "" : "s");

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-[22px] sm:text-[24px] font-semibold tracking-tight text-[var(--cv-ink)]">
            Data Health
          </h1>
          <p className="text-[13px] text-[var(--cv-ink-muted)]">
            Can you trust these numbers, and what should you fix first?
          </p>
        </div>
        <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-full border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[11px] font-semibold text-[var(--cv-ink-muted)]">
          <span>{data.scope}</span>
          <span>·</span>
          <span>as of {formatDayMonth(data.as_of)}</span>
        </div>
      </div>

      {/* Summary */}
      <section className="cv-card p-5 sm:p-6 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-2 min-w-0">
            {pct ? (
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                <span className="text-[30px] sm:text-[34px] font-semibold tracking-tight leading-none text-[var(--cv-ink)]">
                  {pct}
                </span>
                <span className="text-[15px] sm:text-[17px] font-serif-lead text-[var(--cv-ink-muted)]">
                  of your net worth has complete data
                </span>
              </div>
            ) : (
              <div className="font-serif-lead text-[18px] sm:text-[20px] text-[var(--cv-ink)]">
                No priced holdings yet — there is no completeness percentage.
              </div>
            )}
            <p className="text-[12.5px] text-[var(--cv-ink-muted)]">
              {unpricedHoldingsLabel(data.summary.unpriced_count)}
            </p>
            {data.summary.priced_value !== null && data.summary.complete_value !== null && (
              <p className="text-[12.5px] text-[var(--cv-ink-muted)]">
                Complete value <Money value={data.summary.complete_value} privacy={privacy} /> of{" "}
                <Money value={data.summary.priced_value} privacy={privacy} /> across{" "}
                {data.summary.priced_holdings_count} priced holding
                {sWord(data.summary.priced_holdings_count)}.{" "}
                {completeHoldingsLabel(
                  data.summary.complete_holdings_count,
                  data.summary.priced_holdings_count
                )}
              </p>
            )}
          </div>
          {data.summary.attention_count > 0 ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[12px] font-semibold">
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              <span>{attentionCountLabel(data.summary.attention_count)}</span>
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-gain)]/50 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[12px] font-semibold">
              <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
              <span>Everything checked is in order</span>
            </span>
          )}
        </div>

        {data.summary.all_clear && (
          <div className="rounded-[8px] border border-[var(--cv-gain)]/45 bg-[var(--cv-gain-soft)]/60 p-3.5 text-[12.5px] text-[var(--cv-ink)] leading-relaxed">
            <div className="font-semibold text-[var(--cv-gain)] mb-0.5">
              Everything checked is fine.
            </div>
            <div>
              Checked {checked.holdings} holding{sWord(checked.holdings)} against prices, costs,
              purchase dates, tax readings and returns, {checked.reconcile_rows} statement balance
              {sWord(checked.reconcile_rows)}, {checked.sources} statement source
              {sWord(checked.sources)}, {checked.feeds} feed{sWord(checked.feeds)} and the last
              backup — no problems found.
            </div>
          </div>
        )}

        {data.summary.all_clear && (
          <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--cv-ink-muted)]">
            <ShieldCheck className="w-3.5 h-3.5 text-[var(--cv-gain)]" />
            <span>
              Nothing needs attention. Keep importing statements and syncing feeds as they fall
              due.
            </span>
          </div>
        )}
      </section>

      {/* To-do list */}
      {typedGroups.length > 0 && (
        <section className="space-y-3" aria-label="What to fix first">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-[15px] font-semibold text-[var(--cv-ink)]">What to fix first</h2>
            <span className="text-[11.5px] text-[var(--cv-ink-muted)]">
              Ordered by affected value; unknown values last
            </span>
          </div>
          <div className="space-y-3">
            {typedGroups.map((group) => {
              const isOpen = !!expanded[group.code];
              const long = group.items.length > PREVIEW_ITEMS;
              const visible = long && !isOpen ? group.items.slice(0, PREVIEW_ITEMS) : group.items;
              const hiddenCount = group.items.length - visible.length;
              return (
                <div key={group.code} className="cv-card overflow-hidden">
                  <div className="p-4 border-b border-[var(--cv-rule)] bg-[var(--cv-surface-sunken)]/60 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-[13.5px] font-semibold text-[var(--cv-ink)]">
                          {group.label}
                        </h3>
                        <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[10.5px] font-semibold text-[var(--cv-ink-muted)]">
                          {group.items.length} item{group.items.length === 1 ? "" : "s"}
                        </span>
                      </div>
                      <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed max-w-3xl">
                        {maskText(group.explanation, privacy)}
                      </p>
                    </div>
                  </div>
                  <ul className="divide-y divide-[var(--cv-rule)]">
                    {visible.map((item) => (
                      <ItemRow
                        key={item.key}
                        item={item}
                        privacy={privacy}
                        onNavigate={onNavigate}
                      />
                    ))}
                  </ul>
                  {long && (
                    <div className="p-2.5 sm:px-4 border-t border-[var(--cv-rule)]">
                      <button
                        type="button"
                        onClick={() =>
                          setExpanded((cur) => ({ ...cur, [group.code]: !cur[group.code] }))
                        }
                        className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
                        aria-expanded={isOpen}
                      >
                        {isOpen ? (
                          <>
                            <ChevronUp className="w-3.5 h-3.5" />
                            <span>Show fewer</span>
                          </>
                        ) : (
                          <>
                            <ChevronDown className="w-3.5 h-3.5" />
                            <span>
                              Show {hiddenCount} more {group.label.toLowerCase()}
                            </span>
                          </>
                        )}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      <HealthFacts data={data} privacy={privacy} onNavigate={onNavigate} />
    </div>
  );
};
