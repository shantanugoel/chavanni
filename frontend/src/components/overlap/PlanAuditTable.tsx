import { AlertTriangle, CheckCircle2 } from "../ui/icons";
import React from "react";
import type { components } from "../../api/schema";
import { formatDayMonth } from "../../lib/istDate";
import { Money } from "../money/Money";
import { Badge, Card } from "../ui";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type PlanAuditRowDto = components["schemas"]["PlanAuditRowDto"];

const PlanBadge: React.FC<{ plan: string }> = ({ plan }) =>
  plan === "regular" ? (
    <Badge tone="warning">
      <AlertTriangle />
      Regular
    </Badge>
  ) : plan === "direct" ? (
    <Badge tone="gain">
      <CheckCircle2 />
      Direct
    </Badge>
  ) : (
    <Badge>Unknown</Badge>
  );

const percent = (ratio: string | null) => (ratio ? `${ratio}%` : "—");

/** The yearly extra cost, or why there is none to show. */
const ExtraCost: React.FC<{ row: PlanAuditRowDto; privacy: boolean }> = ({ row, privacy }) =>
  row.estimated_annual_drag ? (
    <span className={Number(row.estimated_annual_drag) > 0 ? "text-warning font-semibold" : ""}>
      <Money value={row.estimated_annual_drag} privacy={privacy} />
    </span>
  ) : (
    <>
      <div>—</div>
      {row.cost_note && <div className="text-xs text-ink-muted leading-snug">{row.cost_note}</div>}
    </>
  );

const Source: React.FC<{ source: components["schemas"]["ExpenseRatioSourceDto"] }> = ({ source }) => (
  <p className="text-sm text-ink-muted">
    Expense ratios:{" "}
    <a href={source.url} target="_blank" rel="noreferrer" className="text-accent underline">
      {source.name}
    </a>
    , {source.oldest_date !== source.newest_date && `${formatDayMonth(source.oldest_date)} to `}
    {formatDayMonth(source.newest_date)}
  </p>
);

/** Regular vs Direct Plan Audit. */
export const PlanAuditTable: React.FC<{ data: LookThroughResponse; privacy: boolean }> = ({ data, privacy }) => {
  if (data.plan_audit.length === 0) return null;

  return (
    <section className="space-y-2">
      <h2 className="text-lg font-semibold">Direct vs Regular Plan Audit</h2>
      {data.plan_audit_notes.map((note) => (
        <p key={note} className="text-sm text-ink-muted">
          {note}
        </p>
      ))}
      {data.expense_ratio_source && <Source source={data.expense_ratio_source} />}
      <div className="md:hidden space-y-2" data-testid="plan-audit-cards">
        {data.plan_audit.map((p) => (
          <Card as="article" key={p.instrument_id} className="p-3 space-y-1.5 text-sm">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 font-semibold break-words">{p.scheme_name}</div>
              <div className="shrink-0 font-semibold">
                <Money value={p.market_value} privacy={privacy} />
              </div>
            </div>
            <PlanBadge plan={p.plan_type} />
            <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-ink-muted">
              <span>Regular: <span className="text-ink">{percent(p.regular_ter)}</span></span>
              <span>Direct: <span className="text-ink">{percent(p.direct_ter)}</span></span>
              <span>Dated: <span className="text-ink">{p.ter_date ? formatDayMonth(p.ter_date) : "—"}</span></span>
            </div>
            <div>
              <div className="text-xs text-ink-muted">Extra cost / yr</div>
              <ExtraCost row={p} privacy={privacy} />
            </div>
          </Card>
        ))}
      </div>
      <Card className="hidden md:block overflow-x-auto" tabIndex={0}>
        <table className="cv-ledger-table">
          <thead>
            <tr>
              <th>Plan</th>
              <th>Mutual Fund Scheme</th>
              <th className="num">Market Value</th>
              <th className="num">Regular %</th>
              <th className="num">Direct %</th>
              <th className="num">Dated</th>
              <th className="num">Extra cost / yr</th>
            </tr>
          </thead>
          <tbody>
            {data.plan_audit.map((p) => (
              <tr key={p.instrument_id}>
                <td>
                  <PlanBadge plan={p.plan_type} />
                </td>
                <td className="font-semibold">{p.scheme_name}</td>
                <td className="num">
                  <Money value={p.market_value} privacy={privacy} />
                </td>
                <td className="num">{percent(p.regular_ter)}</td>
                <td className="num">{percent(p.direct_ter)}</td>
                <td className="num whitespace-nowrap">{p.ter_date ? formatDayMonth(p.ter_date) : "—"}</td>
                <td className="num min-w-40">
                  <ExtraCost row={p} privacy={privacy} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </section>
  );
};
