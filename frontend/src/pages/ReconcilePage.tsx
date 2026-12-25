import { Upload } from "../components/ui/icons";
import React, { useMemo } from "react";
import type { components } from "../api/schema";
import { EmptyState } from "../components/common/EmptyState";
import { InstrumentName, OpensUp, TwoLineRow } from "../components/common/TwoLineRow";
import { Money } from "../components/money/Money";
import { Badge, Button, buttonClass, Callout, Card } from "../components/ui";
import { formatDayMonth } from "../lib/istDate";
import { sourceKindLabel } from "../lib/sourceLabels";
import { formatUnits } from "../lib/units";

type ReconcileRowDto = components["schemas"]["ReconcileRowDto"];
type PossibleDoubleCountDto = components["schemas"]["PossibleDoubleCountDto"];

/** Rows that need a look come first. The rest keep the server's order. */
const ROW_ORDER: Record<string, number> = { mismatch: 0, "can't compare": 1 };

/** A row that matches and carries no note says nothing a person has to act on. */
const needsLook = (r: ReconcileRowDto) =>
  r.status !== "match" ||
  Boolean(r.corporate_action_hint || r.outside_broker_hint || r.transcribed_by_agent);

const rowKey = (r: ReconcileRowDto) => `${r.account_id}-${r.instrument_id}-${r.as_of}-${r.status}`;

const Hint: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div
    role="note"
    className="mt-1.5 p-1.5 rounded-box border border-accent/40 bg-accent/5 text-xs text-ink leading-snug break-words"
  >
    {children}
  </div>
);

const ReconcileRow: React.FC<{
  row: ReconcileRowDto;
  privacy: boolean;
  onFix: (row: ReconcileRowDto) => void;
}> = ({ row: r, privacy, onFix }) => {
  const mismatch = r.status === "mismatch";
  const unclear = r.status === "can't compare";
  const diff = Number(r.diff_units);
  const breakdown = r.breakdown ?? [];
  return (
    <li className={`px-3 py-2.5 ${mismatch ? "bg-warning-soft/35" : ""}`}>
      <OpensUp
        summary={
          <TwoLineRow
            title={<InstrumentName name={r.instrument_name} />}
            value={
              mismatch ? (
                <span className="text-loss">
                  {diff > 0 ? "▲ +" : "▼ −"}
                  {formatUnits(Math.abs(diff))}
                </span>
              ) : unclear ? (
                <span className="text-ink-muted">—</span>
              ) : (
                formatUnits(r.reported_units)
              )
            }
            note={`${r.account_label} · ${formatDayMonth(r.as_of)}`}
            subvalue={
              mismatch ? (
                <span className="font-semibold text-warning">Mismatch</span>
              ) : unclear ? (
                <span className="font-semibold">Can&apos;t compare</span>
              ) : needsLook(r) ? (
                // Folded rows sit under a heading that says they match. This one is listed for its note.
                "Matches"
              ) : null
            }
          />
        }
      >
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs text-ink-muted">
          {r.reported_value != null && (
            <>
              <dt>Statement value</dt>
              <dd className="text-ink tabular-nums">
                <Money value={r.reported_value} privacy={privacy} />
              </dd>
            </>
          )}
          <dt>{r.isin ? "ISIN" : "Source"}</dt>
          <dd className={r.isin ? "font-mono-code" : ""}>{r.isin || sourceKindLabel(r.source_kind)}</dd>
          {/* One account on its own only repeats the row. */}
          {breakdown.length > 1 && breakdown.map((b) => (
            <React.Fragment key={`${b.account_label}-${b.as_of ?? ""}`}>
              <dt className="break-words">
                {b.account_label}
                {b.as_of ? ` (${formatDayMonth(b.as_of)})` : ""}
              </dt>
              <dd className="tabular-nums">
                {b.reported_units != null ? `${formatUnits(b.reported_units)} statement, ` : ""}
                {formatUnits(b.computed_units)} ledger
              </dd>
            </React.Fragment>
          ))}
        </dl>
        {r.note && !unclear && <p className="mt-1.5 text-xs text-ink-muted">{r.note}</p>}
      </OpensUp>
      {unclear && r.note && <p className="mt-1 text-xs text-ink-muted leading-snug">{r.note}</p>}
      {(mismatch || unclear) && (
        <div className="mt-1 flex flex-wrap items-center justify-between gap-x-3 text-xs text-ink-muted">
          <span className="tabular-nums">
            {formatUnits(r.reported_units)} on the statement, {formatUnits(r.computed_units)} in your ledger
          </span>
          {mismatch && (
            <Button variant="link" size="sm" onClick={() => onFix(r)}>
              Inspect / fix →
            </Button>
          )}
        </div>
      )}
      {r.transcribed_by_agent && (
        <div className="mt-1 text-xs font-semibold text-warning">Transcribed by an agent</div>
      )}
      {r.corporate_action_hint && <Hint>{r.corporate_action_hint}</Hint>}
      {r.outside_broker_hint && <Hint>{r.outside_broker_hint}</Hint>}
    </li>
  );
};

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
  const mismatchCount = rows.filter((r) => r.status === "mismatch").length;
  const compareCount = rows.filter((r) => r.status === "can't compare").length;
  const nothingChecked = rows.length === 0;

  const { shown, quiet } = useMemo(
    () => ({
      shown: rows
        .filter(needsLook)
        .sort((a, b) => (ROW_ORDER[a.status] ?? 2) - (ROW_ORDER[b.status] ?? 2)),
      quiet: rows.filter((r) => !needsLook(r)),
    }),
    [rows]
  );

  const badgeTone = nothingChecked
    ? "neutral"
    : mismatchCount > 0
    ? "warning"
    : compareCount > 0
    ? "neutral"
    : "gain";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">
            Reconcile statements vs computed ledger
          </h1>
          <p className="text-base text-ink-muted">
            Closing units on CAMS/KFintech/MFCentral and CDSL statements, against the units your transactions
            add up to on that date.
          </p>
        </div>
        <Badge tone={badgeTone}>
          {nothingChecked
            ? "Nothing checked yet"
            : mismatchCount > 0
            ? `${mismatchCount} mismatch${mismatchCount > 1 ? "es" : ""} found${
                compareCount > 0 ? `, ${compareCount} can't compare` : ""
              }`
            : compareCount > 0
            ? `${compareCount} can't compare`
            : "All statements match"}
        </Badge>
      </div>

      {nothingChecked ? (
        <EmptyState
          title="Nothing checked yet"
          action={
            <a
              href="#inbox"
              className={buttonClass("primary", "md")}
            >
              <Upload />
              <span>Import statements</span>
            </a>
          }
        >
          <p>
            Statement closing balances will be compared here with the units your transactions add
            up to, one row per instrument and statement date, with any difference and the value the
            statement reported.
          </p>
          <p className="mt-2">
            Import a CAMS/KFintech/MFCentral mutual fund statement or a CDSL depository statement in Inbox &amp;
            Sync to start checking. Nothing has been checked yet, so no result is good or bad.
          </p>
        </EmptyState>
      ) : (
        <>
          {doubleCounts.length > 0 && (
            <div role="alert">
              <Callout tone="warning">
                <span>
                  <strong>
                    {doubleCounts.length} holding{doubleCounts.length === 1 ? " may" : "s may"} be
                    counted twice.
                  </strong>{" "}
                  The same shares appear as your broker&apos;s trades and again as a depository
                  row. To fix it, undo the depository import (Inbox → History),
                  then import the file again: it will settle the broker trades instead of adding
                  units. Chavanni does not change your ledger by itself.
                </span>
              <ul className="mt-2 space-y-1">
                {doubleCounts.map((d) => (
                  <li key={`${d.instrument_id}-${d.depository_event_ids.join("-")}`}>
                    <span className="font-semibold">{d.instrument_name}</span>:{" "}
                    {formatUnits(d.units, 4)} units · depository import
                    {d.depository_import_ids.length === 1 ? "" : "s"}{" "}
                    {d.depository_import_ids.map((i) => `#${i}`).join(", ") || "—"} ·{" "}
                    {d.depository_accounts.join(", ")} vs {d.broker_accounts.join(", ")}
                  </li>
                ))}
              </ul>
              </Callout>
            </div>
          )}

          {mismatchCount > 0 && (
            <Callout tone="warning">
              <span>
                Mismatches usually indicate a missing opening lot prior to your earliest uploaded
                statement, or an unrecorded stock split/bonus. Click <strong>Inspect / fix →</strong>{" "}
                on any mismatched row to review its lots and transactions.
              </span>
            </Callout>
          )}

          <Card className="text-sm">
            <ul className="divide-y divide-rule" aria-label="Reconcile statement balances">
              {shown.map((r) => (
                <ReconcileRow key={rowKey(r)} row={r} privacy={privacy} onFix={onFixOpeningLot} />
              ))}
              {quiet.length > 0 && (
                <li className="px-3 py-2.5">
                  <OpensUp
                    summary={
                      <span className="text-ink-muted">
                        {quiet.length} {shown.length > 0 ? "other " : ""}
                        {quiet.length === 1 ? "holding matches its statement" : "holdings match their statements"}
                      </span>
                    }
                  >
                    <ul className="-mx-3 -mb-2.5 mt-2.5 divide-y divide-rule border-t border-rule">
                      {quiet.map((r) => (
                        <ReconcileRow key={rowKey(r)} row={r} privacy={privacy} onFix={onFixOpeningLot} />
                      ))}
                    </ul>
                  </OpensUp>
                </li>
              )}
            </ul>
          </Card>
        </>
      )}
    </div>
  );
};
