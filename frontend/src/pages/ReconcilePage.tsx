import React, { useMemo, useState } from "react";
import type { components } from "../api/schema";
import { EmptyState } from "../components/common/EmptyState";
import { Money } from "../components/money/Money";
import { sourceKindLabel } from "../lib/sourceLabels";
import { Badge } from "../components/ui/Badge";
import { Button, ButtonLink } from "../components/ui/Button";
import { SegmentedControl } from "../components/ui/SegmentedControl";
import { StatCard } from "../components/ui/StatCard";
import { AlertIcon, CheckCircleIcon, UploadIcon } from "../components/ui/icons";
import { ScrollArea } from "../components/ui/ScrollArea";

type ReconcileRowDto = components["schemas"]["ReconcileRowDto"];
type PossibleDoubleCountDto = components["schemas"]["PossibleDoubleCountDto"];

export interface ReconcilePageProps {
  rows: ReconcileRowDto[];
  doubleCounts?: PossibleDoubleCountDto[];
  privacy: boolean;
  onFixOpeningLot: (row: ReconcileRowDto) => void;
}

export const ReconcilePage: React.FC<ReconcilePageProps> = ({
  rows,
  doubleCounts = [],
  privacy,
  onFixOpeningLot,
}) => {
  const [filter, setFilter] = useState<"all" | "mismatch" | "ok" | "compare">("all");
  const mismatchCount = rows.filter((r) => r.status === "mismatch").length;
  const compareCount = rows.filter((r) => r.status === "can't compare").length;
  const matchedCount = rows.filter((r) => r.status === "match").length;
  const nothingChecked = rows.length === 0;

  const filteredRows = useMemo(() => {
    if (filter === "mismatch") return rows.filter((r) => r.status === "mismatch");
    if (filter === "ok") return rows.filter((r) => r.status === "match");
    if (filter === "compare") return rows.filter((r) => r.status === "can't compare");
    return rows;
  }, [rows, filter]);

  const badgeClass = nothingChecked
    ? "border-rule-strong bg-surface-sunken text-ink-muted"
    : mismatchCount > 0
    ? "border-warning bg-warning-soft text-warning"
    : compareCount > 0
    ? "border-rule-strong bg-surface-sunken text-ink-muted"
    : "border-gain bg-gain-soft text-gain";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold">
            Reconcile statements vs computed ledger
          </h1>
          <p className="max-w-prose text-sm text-ink-muted">
            Closing units on CAMS/KFintech and CDSL statements, against the units your transactions
            add up to on that date.
          </p>
        </div>
        <span
          className={`px-3 py-1 rounded-sm border text-xs font-medium whitespace-nowrap ${badgeClass}`}
        >
          {nothingChecked
            ? "Nothing checked yet"
            : mismatchCount > 0
            ? `${mismatchCount} mismatch${mismatchCount > 1 ? "es" : ""} found`
            : compareCount > 0
            ? `${compareCount} can't compare`
            : "All statements match"}
        </span>
      </div>

      {nothingChecked ? (
        <EmptyState
          title="Nothing checked yet"
          action={
            <ButtonLink
              href="#inbox"
              variant="primary"
              size="md"
            >
              <UploadIcon className="w-3.5 h-3.5" />
              <span>Import statements</span>
            </ButtonLink>
          }
        >
          <p>
            Statement closing balances will be compared here with the units your transactions add
            up to, one row per instrument and statement date, with any difference and the value the
            statement reported.
          </p>
          <p className="mt-2">
            Import a CAMS/KFintech mutual fund statement or a CDSL depository statement in Inbox &amp;
            Sync to start checking. Nothing has been checked yet, so no result is good or bad.
          </p>
        </EmptyState>
      ) : (
        <>
          {/* Summary Strip + Filter */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4 w-full lg:w-auto lg:min-w-[560px]">
              <StatCard label="Checked" value={rows.length} />
              <StatCard
                label="Matched ✓"
                value={
                  <span className={matchedCount > 0 ? "text-gain" : "text-ink-muted"}>
                    {matchedCount}
                  </span>
                }
              />
              <StatCard
                label="Mismatches"
                value={
                  <span className={mismatchCount > 0 ? "text-warning" : "text-ink-muted"}>
                    {mismatchCount}
                  </span>
                }
              />
              <StatCard
                label="Can't compare"
                value={
                  <span className={compareCount > 0 ? "text-warning" : "text-ink-muted"}>
                    {compareCount}
                  </span>
                }
              />
            </div>

            <SegmentedControl
              ariaLabel="Filter reconciled rows"
              value={filter}
              onChange={setFilter}
              options={[
                { value: "all", label: `All (${rows.length})` },
                { value: "mismatch", label: `Mismatches (${mismatchCount})` },
                { value: "ok", label: `Matched (${matchedCount})` },
                { value: "compare", label: `Can't compare (${compareCount})` },
              ]}
            />
          </div>

          {doubleCounts.length > 0 && (
            <div
              role="alert"
              className="cv-card p-3.5 border-warning/60 bg-warning-soft/50 text-sm text-ink space-y-2"
            >
              <div className="flex items-start gap-2.5">
                <AlertIcon className="w-4 h-4 text-warning shrink-0 mt-0.5" />
                <span>
                  <strong>
                    {doubleCounts.length} holding{doubleCounts.length === 1 ? " may" : "s may"} be
                    counted twice.
                  </strong>{" "}
                  The same shares appear as your broker&apos;s trades and again as a depository
                  row. To fix it, undo the depository import (Inbox &amp; Sync → Import history),
                  then import the file again: it will settle the broker trades instead of adding
                  units. Chavanni does not change your ledger by itself.
                </span>
              </div>
              <ul className="pl-6 space-y-1">
                {doubleCounts.map((d) => (
                  <li key={`${d.instrument_id}-${d.depository_event_ids.join("-")}`}>
                    <span className="font-medium">{d.instrument_name}</span>:{" "}
                    {Number(d.units).toFixed(4)} units · depository import
                    {d.depository_import_ids.length === 1 ? "" : "s"}{" "}
                    {d.depository_import_ids.map((i) => `#${i}`).join(", ") || "—"} ·{" "}
                    {d.depository_accounts.join(", ")} vs {d.broker_accounts.join(", ")}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {mismatchCount > 0 && (
            <div className="cv-card p-3.5 border-warning/60 bg-warning-soft/50 text-sm text-ink flex items-start gap-2.5">
              <AlertIcon className="w-4 h-4 text-warning shrink-0 mt-0.5" />
              <span>
                Mismatches usually indicate a missing opening lot prior to your earliest uploaded
                statement, or an unrecorded stock split/bonus. Click <strong>Inspect / fix →</strong>{" "}
                on any mismatched row to review its lots and transactions.
              </span>
            </div>
          )}

          <ScrollArea label="Reconcile statement balances" frame="card">
            <table className="cv-ledger-table cv-ledger-table-compact text-xs">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Instrument</th>
                  <th>Account</th>
                  <th>As of</th>
                  <th className="num">Statement units</th>
                  <th className="num">Computed units</th>
                  <th className="num">Difference</th>
                  <th className="num">Statement value</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filteredRows.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="text-center py-8 text-ink-muted">
                      {rows.length === 0
                        ? "No statements checked yet. Import a CAMS/KFintech mutual fund statement or a CDSL depository statement in Imports."
                        : "No rows match this filter."}
                    </td>
                  </tr>
                ) : (
                  filteredRows.map((r) => {
                    const diff = Number(r.diff_units);
                    const isMismatch = r.status === "mismatch";
                    const isCompare = r.status === "can't compare";
                    return (
                      <tr
                        key={`${r.account_id}-${r.instrument_id}-${r.as_of}-${r.status}`}
                        className={isMismatch ? "bg-warning-soft/35" : ""}
                      >
                        <td>
                          {isMismatch ? (
                            <Badge tone="warning" className="whitespace-nowrap">
                              <AlertIcon className="w-3 h-3" />
                              Mismatch
                            </Badge>
                          ) : isCompare ? (
                            <Badge className="whitespace-nowrap">
                              <AlertIcon className="w-3 h-3" />
                              Can&apos;t compare
                            </Badge>
                          ) : (
                            <Badge tone="positive" className="whitespace-nowrap">
                              <CheckCircleIcon className="w-3 h-3" />✓ Matches
                            </Badge>
                          )}
                        </td>
                        <td className="max-w-[170px]">
                          <div className="font-medium break-words">{r.instrument_name}</div>
                          <div className="font-mono text-2xs text-ink-muted">
                            {r.isin || sourceKindLabel(r.source_kind)}
                          </div>
                        </td>
                        <td className="text-xs max-w-[220px] break-words">
                          <div>{r.account_label}</div>
                          {((r.breakdown ?? []).length > 0 || r.note) && (
                            <details className="text-2xs text-ink-muted mt-0.5">
                              <summary className="cursor-pointer text-accent font-medium whitespace-nowrap">
                                Details
                              </summary>
                              {(r.breakdown ?? []).length > 0 && (
                                <div className="mt-0.5">
                                  {(r.breakdown ?? [])
                                    .map(
                                      (b) =>
                                        `${b.account_label}${b.as_of ? ` (${b.as_of})` : ""}: ${
                                          b.reported_units != null
                                            ? `${Number(b.reported_units).toFixed(4)} statement, `
                                            : ""
                                        }${Number(b.computed_units).toFixed(4)} ledger`
                                    )
                                    .join(" · ")}
                                </div>
                              )}
                              {r.note && <div className="mt-0.5">{r.note}</div>}
                            </details>
                          )}
                        </td>
                        <td className="font-mono text-xs whitespace-nowrap">{r.as_of}</td>
                        <td className="num">{Number(r.reported_units).toFixed(4)}</td>
                        <td className="num">{Number(r.computed_units).toFixed(4)}</td>
                        <td
                          className={`num font-medium whitespace-nowrap ${
                            isMismatch ? "text-loss" : "text-ink-muted"
                          }`}
                        >
                          {isCompare
                            ? "—"
                            : isMismatch
                            ? `${diff > 0 ? "▲ +" : "▼ −"}${Math.abs(diff).toFixed(4)}`
                            : "0.0000"}
                        </td>
                        <td className="num">
                          <Money value={r.reported_value} privacy={privacy} />
                        </td>
                        <td className="whitespace-nowrap pr-2">
                          {isMismatch && (
                            <Button
                              onClick={() => onFixOpeningLot(r)}
                              variant="link"
                              size="sm"
                            >
                              Inspect / fix →
                            </Button>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </ScrollArea>
        </>
      )}
    </div>
  );
};
