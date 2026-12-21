import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { InfoTip } from "../common/InfoTip";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { RuleDetails } from "./RuleDetails";
import { qualityBrief } from "../../lib/quality";
import {
  evidenceLabel,
  evidenceTone,
  formatSectionRef,
  plainBucket,
  rowEvidence,
  fmtCompactInrAxis,
} from "../../lib/tax";
import { categoryAxis, chartLegend, chartTooltip, valueAxis } from "../../charts/options";
import type { ChartTokens } from "../../charts/theme";
import { Badge } from "../ui/Badge";
import { IconButton } from "../ui/IconButton";
import { StatCard } from "../ui/StatCard";
import { ChevronDownIcon, ChevronRightIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type IncomeResponse = components["schemas"]["IncomeResponse"];

export const TaxIncomeView: React.FC<{
  income: IncomeResponse | null;
  privacy: boolean;
  themeKey: string;
  expandedIncomeKey: number | null;
  setExpandedIncomeKey: React.Dispatch<React.SetStateAction<number | null>>;
}> = ({ income, privacy, themeKey, expandedIncomeKey, setExpandedIncomeKey }) => {
  const incomeChartOption = useMemo(
    () => (tokens: ChartTokens) => {
      const pts = income?.monthly_series || [];
      return {
        tooltip: {
          ...chartTooltip(tokens),
          valueFormatter: (value: unknown) =>
            privacy ? "₹••••" : `₹${Number(value || 0).toLocaleString("en-IN")}`,
        },
        legend: { ...chartLegend(tokens), type: "scroll" as const },
        grid: { left: 56, right: 16, top: 28, bottom: 26 },
        xAxis: categoryAxis(tokens, pts.map((m) => m.label)),
        yAxis: valueAxis(tokens, (v: number) => fmtCompactInrAxis(v, privacy)),
        series: [
          {
            name: "Taxable Dividends",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.brand, borderRadius: [2, 2, 0, 0] },
            data: pts.map((m) => Number(m.taxable_dividend)),
          },
          {
            name: "Exempt Dividends",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.palette[4] },
            data: pts.map((m) => Number(m.exempt_dividend)),
          },
          {
            name: "Taxable Interest / SGB",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.palette[1] },
            data: pts.map((m) => (m.taxable_interest === null ? null : Number(m.taxable_interest))),
          },
          {
            name: "Exempt Interest",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.gain },
            data: pts.map((m) => (m.exempt_interest === null ? null : Number(m.exempt_interest))),
          },
        ],
      };
    },
    [income, privacy]
  );

  if (!income) return null;
    const exemptDivVal = Number(income.exempt_dividend || 0);
    const exemptVal = Number(income.exempt_interest || 0);
    const taxableUnknown =
      income.taxable_interest === null && Number(income.taxable_dividend) === 0;
    return (
      <div className="space-y-4">
        {income.events.length === 0 && (
          <div className="cv-card p-5 sm:p-6 space-y-2">
            <h2 className="text-xl font-semibold text-ink">
              No dividends or interest yet
            </h2>
            <p className="text-sm text-ink-muted leading-relaxed max-w-2xl">
              Dividends, mutual fund IDCW, SGB coupons and EPF/PPF interest for FY {income.fy} will
              appear here as a monthly chart, a per-instrument summary and a ledger of payouts.
            </p>
            <p className="text-sm text-ink-muted leading-relaxed max-w-2xl">
              Import a statement or add a dividend or interest transaction in Holdings to see income
              and its tax treatment here.
            </p>
          </div>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          <StatCard
            label={`Total Income (FY ${income.fy})`}
            value={
              <span className="flex min-w-0 flex-wrap items-center gap-1.5">
                <Money value={income.total_income} privacy={privacy} decimals={2} />
                <QualityBadge quality={income.quality} subject="Income totals" compact />
              </span>
            }
          />
          <StatCard
            label={
              <span className="flex min-w-0 flex-wrap items-center gap-1 py-1">
                <span>Taxable dividends &amp; interest</span>
                <InfoTip term="IFOS" />
                {income.not_verified && (
                  <Badge tone="warning" className="whitespace-nowrap">
                    Not verified
                  </Badge>
                )}
                <QualityBadge quality={income.quality} subject="Taxable interest" compact />
              </span>
            }
            value={
              <Money
                value={
                  taxableUnknown
                    ? null
                    : Number(income.taxable_dividend) + Number(income.taxable_interest ?? 0)
                }
                privacy={privacy}
                decimals={2}
              />
            }
            caption={
              <>
                <div>
                  Dividends:{" "}
                  <Money value={income.taxable_dividend} privacy={privacy} decimals={2} /> ·
                  Interest: <Money value={income.taxable_interest} privacy={privacy} decimals={2} />
                </div>
                {Number(income.unknown_interest) > 0 && (
                  <div className="text-warning">
                    Unknown interest left out:{" "}
                    <Money value={income.unknown_interest} privacy={privacy} decimals={2} /> (split
                    unknown)
                  </div>
                )}
              </>
            }
          />
          <StatCard
            label="Exempt Dividends (pre-Apr 2020)"
            value={
              <span className={exemptDivVal > 0 ? "text-gain" : "text-ink-muted"}>
                <Money value={income.exempt_dividend} privacy={privacy} decimals={2} neutralZero />
              </span>
            }
          />
          <StatCard
            label={
              <span className="flex min-w-0 flex-wrap items-center gap-1 py-1">
                <span>Exempt Interest (PPF / Exempt EPF)</span>
                <QualityBadge quality={income.quality} subject="Exempt interest" compact />
              </span>
            }
            value={
              <span className={exemptVal > 0 ? "text-gain" : "text-ink-muted"}>
                <Money value={income.exempt_interest} privacy={privacy} decimals={2} neutralZero />
              </span>
            }
          />
        </div>

        <section className="cv-card p-3.5 space-y-2" aria-label="Income breakdown">
          <div className="text-2xs font-medium text-ink-muted">
            Income breakdown
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
            <div>
              <div className="text-ink-muted">Total dividends</div>
              <div className="font-medium">
                <Money value={income.total_dividend} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Gross interest</div>
              <div className="font-medium">
                <Money value={income.gross_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">EPF taxable interest</div>
              <div className="font-medium">
                <Money value={income.epf_taxable_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">EPF exempt interest</div>
              <div className="font-medium">
                <Money value={income.epf_exempt_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">EPF interest with unknown split</div>
              <div className="font-medium">
                <Money value={income.epf_unknown_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">SGB coupons</div>
              <div className="font-medium">
                <Money value={income.sgb_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">PPF interest (exempt)</div>
              <div className="font-medium">
                <Money value={income.ppf_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-ink-muted">Other taxable interest</div>
              <div className="font-medium">
                <Money value={income.other_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
          </div>
          <div className="pt-2 border-t border-rule space-y-1">
            <div className="text-2xs font-medium text-ink-muted">
              Dividends by period (Form ITR-2, Schedule OS item 10)
            </div>
            <ScrollArea label="Dividends by period" frame="none">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Period</th>
                    <th className="num">Taxable</th>
                    <th className="num">Exempt</th>
                    <th className="num">Total</th>
                  </tr>
                </thead>
                <tbody>
                  {(income.dividend_quarters ?? []).map((q) => (
                    <tr key={`${q.quarter}-${q.label}`}>
                      <td>{q.label}</td>
                      <td className="num">
                        <Money value={q.taxable_dividend} privacy={privacy} decimals={2} />
                      </td>
                      <td className="num">
                        <Money value={q.exempt_dividend} privacy={privacy} decimals={2} />
                      </td>
                      <td className="num">
                        <Money value={q.total_dividend} privacy={privacy} decimals={2} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollArea>
            <p className="max-w-prose text-2xs text-ink-muted">
              {income.dividend_quarter_basis}
            </p>
          </div>
        </section>

        {income.quality.state !== "exact" && (
          <div
            role="status"
            className="p-3 rounded-md border border-warning/50 bg-warning-soft text-sm leading-relaxed text-ink flex flex-wrap items-start gap-2"
          >
            <span className="min-w-0 flex-1">{qualityBrief(income.quality, privacy)}</span>
            <QualityBadge quality={income.quality} subject="Income quality" compact />
          </div>
        )}

        {income.rule_notes.length > 0 && (
          <section
            className="cv-card p-3.5 space-y-2"
            aria-label="Dividend tax rules"
          >
            <div className="text-2xs font-medium text-ink-muted">
              Dividend tax rules
            </div>
            <ul className="space-y-1.5 text-xs leading-relaxed">
              {income.rule_notes.map((r) => (
                <li key={`${r.section}-${r.status}`} className="flex items-start gap-2">
                  <Badge
                    tone={r.status === "not_verified"
                        ? "warning"
                        : "neutral"} className="shrink-0 whitespace-nowrap"
                  >
                    {r.status === "not_verified" ? "Not verified" : formatSectionRef(r.section)}
                  </Badge>
                  <span className="min-w-0 text-ink">
                    {r.status === "not_verified" && (
                      <strong>{formatSectionRef(r.section)}: </strong>
                    )}
                    {r.note}
                  </span>
                </li>
              ))}
            </ul>
            {Number(income.dividend_115bbda_taxable) > 0 && (
              <p className="text-xs text-warning">
                Company dividend excess treated as taxable under s.115BBDA:{" "}
                <Money value={income.dividend_115bbda_taxable} privacy={privacy} decimals={2} />.
                Not verified.
              </p>
            )}
          </section>
        )}

        <LedgerChart
          title="Monthly Dividend & Interest Cashflow (Apr–Mar)"
          ariaSummary="Stacked bar chart of monthly taxable dividends, exempt dividends, taxable interest, and exempt interest."
          height={230}
          headingLevel={2}
          themeKey={`${themeKey}-${privacy}`}
          buildOption={incomeChartOption}
          tableHeaders={[
            "Month",
            "Taxable Div (₹)",
            "Exempt Div (₹)",
            "Taxable Int (₹)",
            "Exempt Int (₹)",
            "Unknown Int (₹)",
            "Total (₹)",
          ]}
          tableRows={income.monthly_series.map((m) => [
            m.label,
            privacy ? "₹ •••••" : m.taxable_dividend,
            privacy ? "₹ •••••" : m.exempt_dividend,
            privacy ? "₹ •••••" : m.taxable_interest ?? "—",
            privacy ? "₹ •••••" : m.exempt_interest ?? "—",
            privacy ? "₹ •••••" : m.unknown_interest,
            privacy ? "₹ •••••" : m.total,
          ])}
        />

        <div className="space-y-4">
          <section className="space-y-2">
            <h3 className="text-base font-medium">By Instrument</h3>
            <ScrollArea label="Income by instrument" frame="card">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Instrument</th>
                    <th className="num">Payouts</th>
                    <th className="num">Taxable</th>
                    <th className="num">Exempt</th>
                    <th className="num">Unknown</th>
                    <th className="num">Total</th>
                  </tr>
                </thead>
                <tbody>
                  {income.by_instrument.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="text-center py-5 text-ink-muted">
                        No dividend or interest payouts in FY {income.fy} yet. Import a statement or add a payout in Holdings.
                      </td>
                    </tr>
                  ) : (
                    income.by_instrument.map((r) => (
                      <tr key={r.instrument_id}>
                        <td className="font-medium">
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            <span>{r.instrument_name}</span>
                            <QualityBadge
                              quality={r.quality}
                              subject={`${r.instrument_name} income`}
                              compact
                            />
                          </span>
                        </td>
                        <td className="num">{r.events_count}</td>
                        <td className="num">
                          <Money value={r.taxable_amount} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money
                            value={r.exempt_amount}
                            privacy={privacy}
                            decimals={2}
                            neutralZero
                          />
                        </td>
                        <td className="num">
                          <Money
                            value={r.unknown_interest}
                            privacy={privacy}
                            decimals={2}
                            neutralZero
                          />
                        </td>
                        <td className="num font-medium">
                          <Money value={r.total_amount} privacy={privacy} decimals={2} />
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollArea>
          </section>

          <section className="space-y-2">
            <h3 className="text-base font-medium">Payout Ledger ({income.events.length})</h3>
            <ScrollArea label="Income ledger" frame="card" className="max-h-[340px]">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Instrument</th>
                    <th>Type</th>
                    <th className="num">Amount</th>
                    <th className="num">Taxable</th>
                    <th className="num">Exempt</th>
                    <th>Rule</th>
                  </tr>
                </thead>
                <tbody>
                  {income.events.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="text-center py-5 text-ink-muted">
                        No payouts recorded yet. Import a statement or add a dividend or interest transaction in Holdings.
                      </td>
                    </tr>
                  ) : (
                    income.events.map((e) => {
                      const open = expandedIncomeKey === e.event_id;
                      const ruleText = e.rule_section
                        ? formatSectionRef(e.rule_section)
                        : plainBucket(e.tax_bucket);
                      return (
                        <React.Fragment key={e.event_id}>
                          <tr>
                            <td className="font-mono text-xs whitespace-nowrap">
                              {e.trade_date}
                            </td>
                            <td className="font-medium">{e.instrument_name}</td>
                            <td className="text-xs">{e.event_type}</td>
                            <td className="num">
                              <Money value={e.amount} privacy={privacy} decimals={2} />
                            </td>
                            <td className="num">
                              <Money value={e.taxable_amount} privacy={privacy} decimals={2} />
                            </td>
                            <td className="num">
                              <Money value={e.exempt_amount} privacy={privacy} decimals={2} neutralZero />
                            </td>
                            <td className="text-xs whitespace-nowrap">
                              <span className="inline-flex flex-wrap items-center gap-1">
                                <IconButton
                                  aria-expanded={open}
                                  aria-controls={`income-details-${e.event_id}`}
                                  aria-label={`${open ? "Hide" : "Show"} tax rules and assumptions for ${e.instrument_name} on ${e.trade_date}`}
                                  onClick={() => setExpandedIncomeKey(open ? null : e.event_id)}
                                >
                                  {open ? <ChevronDownIcon className="w-3.5 h-3.5" aria-hidden /> : <ChevronRightIcon className="w-3.5 h-3.5" aria-hidden />}
                                </IconButton>
                                <span>{ruleText}</span>
                                <Badge
                                  tone={evidenceTone(rowEvidence(e.rule_evidence, e.rule_status), false)} className="whitespace-nowrap"
                                >
                                  {evidenceLabel(rowEvidence(e.rule_evidence, e.rule_status), false)}
                                </Badge>
                                <QualityBadge
                                  quality={e.quality}
                                  subject={`Income on ${e.trade_date}`}
                                  compact
                                />
                              </span>
                            </td>
                          </tr>
                          {open && (
                            <tr className="cv-expanded-row">
                              <td colSpan={7}>
                                <div id={`income-details-${e.event_id}`} className="cv-expanded-cell">
                                  <RuleDetails
                                    rules={e.rules}
                                    assumptions={e.assumptions}
                                    ruleVersion={e.rule_version}
                                    ruleNote={null}
                                    quality={e.quality}
                                    privacy={privacy}
                                  />
                                </div>
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })
                  )}
                </tbody>
              </table>
            </ScrollArea>
          </section>
        </div>
      </div>
    );

};
