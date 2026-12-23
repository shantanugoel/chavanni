import React, { useMemo, useState } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { FxValueNote } from "../holdings/FxValueNote";
import { Money } from "../money/Money";
import type { OverviewNavigate } from "../../lib/overview";
import { fmtCompactInr } from "../../lib/overview";
import { buildMonthlyCashflowOption } from "../../lib/overviewCharts";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewTopHoldings: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  themeKey: string;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, themeKey, onNavigate }) => {
  const [topHoldingsShowTable, setTopHoldingsShowTable] = useState(false);
  const topHoldings = useMemo(() => data.top_holdings || [], [data.top_holdings]);
  const monthlyCfs = useMemo(() => data.monthly_cashflows || [], [data.monthly_cashflows]);
  const net12mInflow = useMemo(
    () => monthlyCfs.reduce((sum, m) => sum + Number(m.net || 0), 0),
    [monthlyCfs]
  );
  const maxTopWeight = Math.max(1, ...topHoldings.map((h) => Number(h.weight_pct || 0)));
  const monthlyCashflowOption = useMemo(
    () => buildMonthlyCashflowOption(monthlyCfs, privacy),
    [monthlyCfs, privacy]
  );
  const unclearMonths = useMemo(
    () => monthlyCfs.filter((m) => m.unclear),
    [monthlyCfs]
  );
  return (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <section className="cv-card p-4 flex flex-col justify-between">
              <div className="flex items-center justify-between gap-2 mb-3">
                <div>
                  <h3 className="text-[13px] font-semibold tracking-tight">
                    Top Holdings by Weight
                  </h3>
                  <p className="text-[11px] text-[var(--cv-ink-muted)]">
                    Click any row to inspect lots &amp; transactions
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onNavigate("holdings")}
                    className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    All →
                  </button>
                  <button
                    type="button"
                    aria-pressed={topHoldingsShowTable}
                    onClick={() => setTopHoldingsShowTable((v) => !v)}
                    className="text-[11px] font-semibold px-2 py-0.5 rounded-[2px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                  >
                    {topHoldingsShowTable ? "Bars" : "Table"}
                  </button>
                </div>
              </div>

              {topHoldingsShowTable ? (
                <div className="overflow-auto max-h-[240px] border border-[var(--cv-rule)] rounded-[2px]" tabIndex={0}>
                  <table className="cv-ledger-table cv-ledger-table-compact">
                    <thead>
                      <tr>
                        <th>Holding</th>
                        <th className="num">Weight</th>
                        <th className="num">Value</th>
                        <th className="num">P&amp;L %</th>
                      </tr>
                    </thead>
                    <tbody>
                      {topHoldings.map((h) => (
                        <tr
                          key={h.instrument_id}
                          onClick={() =>
                            onNavigate("holdings", { instrumentId: h.instrument_id })
                          }
                          className="cursor-pointer"
                        >
                          <td className="font-semibold max-w-[180px]">
                            <div className="truncate">{h.name}</div>
                            {h.pending_bonus_note && (
                              <div className="text-[10px] font-normal text-[var(--cv-warning)] whitespace-normal leading-snug">
                                {h.pending_bonus_note}
                              </div>
                            )}
                          </td>
                          <td className="num">{h.weight_pct}%</td>
                          <td className="num">
                            <Money value={h.market_value} privacy={privacy} />
                            <FxValueNote holding={h} privacy={privacy} nowrap />
                          </td>
                          <td className="num">
                            {h.unrealized_gain_pct !== null ? `${h.unrealized_gain_pct}%` : "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="space-y-2">
                  {topHoldings.map((h) => {
                    const barPct = Math.min(
                      100,
                      (Number(h.weight_pct || 0) / maxTopWeight) * 100
                    );
                    const gainNum =
                      h.unrealized_gain_pct !== null ? Number(h.unrealized_gain_pct) : null;
                    return (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full text-left p-1.5 -mx-1.5 rounded-[2px] hover:bg-[var(--cv-surface-sunken)] transition-colors space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2 text-[12px]">
                          <span className="font-semibold truncate text-[var(--cv-ink)]">
                            {h.name}
                          </span>
                          <div className="flex items-center gap-2 shrink-0">
                            <span className="text-[11px] text-[var(--cv-ink-muted)]">
                              <Money value={h.market_value} privacy={privacy} compact />
                            </span>
                            <span className="font-semibold w-11 text-right">{h.weight_pct}%</span>
                          </div>
                        </div>
                        {h.pending_bonus_note && (
                          <div className="text-[10px] text-[var(--cv-warning)] leading-snug">
                            {h.pending_bonus_note}
                          </div>
                        )}
                        <FxValueNote holding={h} privacy={privacy} />
                        <div className="flex items-center gap-2">
                          <div className="flex-1 h-1.5 rounded-full bg-[var(--cv-surface-sunken)] overflow-hidden">
                            <div
                              className="h-full rounded-full bg-[var(--cv-accent)]"
                              style={{ width: `${barPct}%` }}
                            />
                          </div>
                          {gainNum !== null && (
                            <span
                              className={`text-[10px] font-semibold w-12 text-right ${
                                gainNum >= 0 ? "text-[var(--cv-gain)]" : "text-[var(--cv-loss)]"
                              }`}
                            >
                              {gainNum >= 0 ? "+" : "−"}
                              {Math.abs(gainNum).toFixed(1)}%
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>

            <div>
              <LedgerChart
                title="Monthly Cashflows (Last 12M)"
                subtitle={`Net 12M flow: ${fmtCompactInr(net12mInflow, privacy)}`}
                ariaSummary="Bar chart of monthly inflows and outflows over the past 12 months."
                height={236}
                headingLevel={2}
                themeKey={`${themeKey}-cf-${privacy}`}
                buildOption={monthlyCashflowOption}
                tableHeaders={["Month", "Inflows (₹)", "Outflows (₹)", "Net (₹)"]}
                tableRows={monthlyCfs.map((m) => [
                  m.unclear ? `${m.label} (unclear)` : m.label,
                  privacy ? "₹ •••••" : Number(m.inflow).toLocaleString("en-IN"),
                  privacy ? "₹ •••••" : Number(m.outflow).toLocaleString("en-IN"),
                  privacy ? "₹ •••••" : Number(m.net).toLocaleString("en-IN"),
                ])}
              />
              {unclearMonths.length > 0 && (
                <p
                  role="note"
                  className="mt-1.5 text-[11px] text-[var(--cv-warning)] leading-snug"
                >
                  Unclear transfers in {unclearMonths.map((m) => m.label).join(", ")}{" "}
                  could not be matched between family members; their amounts are left out of
                  Monthly Cashflows.
                </p>
              )}
            </div>
          </div>
  );
};
