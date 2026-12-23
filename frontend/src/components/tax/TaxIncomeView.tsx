import { ChevronDown, ChevronRight } from "lucide-react";
import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerChart } from "../../charts/LedgerChart";
import { InfoTip } from "../common/InfoTip";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { RuleDetails } from "./RuleDetails";
import { formatFxRate } from "../../lib/fx";
import { qualityBrief } from "../../lib/quality";
import {
  evidenceLabel,
  evidencePillClass,
  formatSectionRef,
  plainBucket,
  rowEvidence,
  fmtCompactInrAxis,
} from "../../lib/tax";

type IncomeResponse = components["schemas"]["IncomeResponse"];

export const TaxIncomeView: React.FC<{
  income: IncomeResponse | null;
  privacy: boolean;
  themeKey: string;
  expandedIncomeKey: number | null;
  setExpandedIncomeKey: React.Dispatch<React.SetStateAction<number | null>>;
}> = ({ income, privacy, themeKey, expandedIncomeKey, setExpandedIncomeKey }) => {
  const incomeChartOption = useMemo(
    () => (tokens: ReturnType<typeof import("../../charts/theme").readChartTokens>) => {
      const pts = income?.monthly_series || [];
      return {
        tooltip: {
          trigger: "axis" as const,
          backgroundColor: tokens.surfaceRaised,
          borderColor: tokens.rule,
          textStyle: { color: tokens.ink, fontSize: 12 },
          valueFormatter: (value: unknown) =>
            privacy ? "₹••••" : `₹${Number(value || 0).toLocaleString("en-IN")}`,
        },
        legend: {
          type: "scroll" as const,
          top: 0,
          right: 0,
          textStyle: { color: tokens.inkMuted, fontSize: 11 },
        },
        grid: { left: 56, right: 16, top: 28, bottom: 26 },
        xAxis: {
          type: "category" as const,
          data: pts.map((m) => m.label),
          axisLine: { lineStyle: { color: tokens.rule } },
          axisLabel: { color: tokens.inkMuted, fontSize: 11 },
        },
        yAxis: {
          type: "value" as const,
          axisLabel: {
            color: tokens.inkMuted,
            fontSize: 11,
            formatter: (v: number) => fmtCompactInrAxis(v, privacy),
          },
          splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
        },
        series: [
          {
            name: "Taxable Dividends",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.accent, borderRadius: [2, 2, 0, 0] },
            data: pts.map((m) => Number(m.taxable_dividend)),
          },
          {
            name: "Exempt Dividends",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.palette[2] ?? tokens.accent },
            data: pts.map((m) => Number(m.exempt_dividend)),
          },
          {
            name: "Taxable Interest / SGB",
            type: "bar" as const,
            stack: "inc",
            barMaxWidth: 20,
            itemStyle: { color: tokens.gold },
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
            <h2 className="font-serif-display text-[21px] leading-tight text-[var(--cv-ink)]">
              No dividends or interest yet
            </h2>
            <p className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed max-w-2xl">
              Dividends, mutual fund IDCW, SGB coupons and EPF/PPF interest for FY {income.fy} will
              appear here as a monthly chart, a per-instrument summary and a ledger of payouts.
            </p>
            <p className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed max-w-2xl">
              Import a statement or add a dividend or interest transaction in Holdings to see income
              and its tax treatment here.
            </p>
          </div>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Total Income (FY {income.fy})
            </div>
            <div className="text-[20px] font-semibold flex flex-wrap items-center gap-1.5 min-w-0">
              <Money value={income.total_income} privacy={privacy} decimals={2} />
              <QualityBadge quality={income.quality} subject="Income totals" compact />
            </div>
          </div>
          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1 flex-wrap min-w-0">
              <span>Taxable dividends &amp; interest</span>
              <InfoTip term="IFOS" />
              {income.not_verified && (
                <span className="px-1.5 py-0.5 rounded-[2px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10px] normal-case tracking-normal whitespace-nowrap">
                  Not verified
                </span>
              )}
              <QualityBadge quality={income.quality} subject="Taxable interest" compact />
            </div>
            <div className="text-[20px] font-semibold">
              <Money
                value={
                  taxableUnknown
                    ? null
                    : Number(income.taxable_dividend) + Number(income.taxable_interest ?? 0)
                }
                privacy={privacy}
                decimals={2}
              />
            </div>
            <div className="text-[11px] text-[var(--cv-ink-muted)]">
              Dividends: <Money value={income.taxable_dividend} privacy={privacy} decimals={2} /> ·
              Interest: <Money value={income.taxable_interest} privacy={privacy} decimals={2} />
            </div>
            {Number(income.unknown_interest) > 0 && (
              <div className="text-[11px] text-[var(--cv-warning)]">
                Unknown interest left out:{" "}
                <Money value={income.unknown_interest} privacy={privacy} decimals={2} /> (split
                unknown)
              </div>
            )}
          </div>
          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Exempt Dividends (pre-Apr 2020)
            </div>
            <div
              className={`text-[20px] font-semibold ${
                exemptDivVal > 0 ? "text-[var(--cv-gain)]" : "text-[var(--cv-ink-muted)]"
              }`}
            >
              <Money value={income.exempt_dividend} privacy={privacy} decimals={2} neutralZero />
            </div>
          </div>
          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1 flex-wrap min-w-0">
              <span>Exempt Interest (PPF / Exempt EPF)</span>
              <QualityBadge quality={income.quality} subject="Exempt interest" compact />
            </div>
            <div
              className={`text-[20px] font-semibold ${
                exemptVal > 0 ? "text-[var(--cv-gain)]" : "text-[var(--cv-ink-muted)]"
              }`}
            >
              <Money value={income.exempt_interest} privacy={privacy} decimals={2} neutralZero />
            </div>
          </div>
        </div>

        <section className="cv-card p-3.5 space-y-2" aria-label="Income breakdown">
          <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
            Income breakdown
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-[12px]">
            <div>
              <div className="text-[var(--cv-ink-muted)]">Total dividends</div>
              <div className="font-semibold">
                <Money value={income.total_dividend} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">Gross interest</div>
              <div className="font-semibold">
                <Money value={income.gross_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">EPF taxable interest</div>
              <div className="font-semibold">
                <Money value={income.epf_taxable_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">EPF exempt interest</div>
              <div className="font-semibold">
                <Money value={income.epf_exempt_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">EPF interest with unknown split</div>
              <div className="font-semibold">
                <Money value={income.epf_unknown_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">SGB coupons</div>
              <div className="font-semibold">
                <Money value={income.sgb_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">PPF interest (exempt)</div>
              <div className="font-semibold">
                <Money value={income.ppf_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
            <div>
              <div className="text-[var(--cv-ink-muted)]">Other taxable interest</div>
              <div className="font-semibold">
                <Money value={income.other_interest} privacy={privacy} decimals={2} />
              </div>
            </div>
          </div>
          <div className="pt-2 border-t border-[var(--cv-rule)] space-y-1">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Dividends by period (Form ITR-2, Schedule OS item 10)
            </div>
            <div className="overflow-x-auto">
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
            </div>
            <p className="text-[11px] text-[var(--cv-ink-muted)]">
              {income.dividend_quarter_basis}
            </p>
          </div>
        </section>

        {income.quality.state !== "exact" && (
          <div
            role="status"
            className="p-3 rounded-[2px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12.5px] leading-relaxed text-[var(--cv-ink)] flex flex-wrap items-start gap-2"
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
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Dividend tax rules
            </div>
            <ul className="space-y-1.5 text-[12px] leading-relaxed">
              {income.rule_notes.map((r) => (
                <li key={`${r.section}-${r.status}`} className="flex items-start gap-2">
                  <span
                    className={`shrink-0 px-1.5 py-0.5 rounded-[2px] text-[10px] font-semibold border whitespace-nowrap ${
                      r.status === "not_verified"
                        ? "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]"
                        : "border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]"
                    }`}
                  >
                    {r.status === "not_verified" ? "Not verified" : formatSectionRef(r.section)}
                  </span>
                  <span className="min-w-0 text-[var(--cv-ink)]">
                    {r.status === "not_verified" && (
                      <strong>{formatSectionRef(r.section)}: </strong>
                    )}
                    {r.note}
                  </span>
                </li>
              ))}
            </ul>
            {Number(income.dividend_115bbda_taxable) > 0 && (
              <p className="text-[11.5px] text-[var(--cv-warning)]">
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
            <h3 className="text-[14px] font-semibold">By Instrument</h3>
            <div className="cv-card overflow-x-auto" tabIndex={0}>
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
                      <td colSpan={6} className="text-center py-5 text-[var(--cv-ink-muted)]">
                        No dividend or interest payouts in FY {income.fy} yet. Import a statement or add a payout in Holdings.
                      </td>
                    </tr>
                  ) : (
                    income.by_instrument.map((r) => (
                      <tr key={r.instrument_id}>
                        <td className="font-semibold">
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
                        <td className="num font-semibold">
                          <Money value={r.total_amount} privacy={privacy} decimals={2} />
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>

          <section className="space-y-2">
            <h3 className="text-[14px] font-semibold">Payout Ledger ({income.events.length})</h3>
            <div className="cv-card overflow-x-auto max-h-[340px]" tabIndex={0}>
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
                      <td colSpan={7} className="text-center py-5 text-[var(--cv-ink-muted)]">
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
                            <td className="font-mono-code text-[12px] whitespace-nowrap">
                              {e.trade_date}
                            </td>
                            <td className="font-semibold">{e.instrument_name}</td>
                            <td className="text-[12px]">{e.event_type}</td>
                            <td className="num">
                              {e.amount === null ? (
                                <span className="text-[var(--cv-ink-muted)]">Unknown</span>
                              ) : (
                                <Money value={e.amount} privacy={privacy} decimals={2} />
                              )}
                              {e.native_currency && (
                                <span className="block text-[10.5px] text-[var(--cv-ink-muted)]">
                                  <Money
                                    value={e.native_amount}
                                    currency={e.native_currency}
                                    privacy={privacy}
                                  />
                                  <span className="block whitespace-nowrap">
                                    {e.fx_rate
                                      ? `at ${formatFxRate(e.fx_rate)}${e.fx_rate_source ? ` (${e.fx_rate_source})` : ""}`
                                      : `No ${e.native_currency} rate`}
                                  </span>
                                </span>
                              )}
                            </td>
                            <td className="num">
                              <Money value={e.taxable_amount} privacy={privacy} decimals={2} />
                            </td>
                            <td className="num">
                              <Money value={e.exempt_amount} privacy={privacy} decimals={2} neutralZero />
                            </td>
                            <td className="text-[11.5px] whitespace-nowrap">
                              <span className="inline-flex flex-wrap items-center gap-1">
                                <button
                                  type="button"
                                  aria-expanded={open}
                                  aria-controls={`income-details-${e.event_id}`}
                                  aria-label={`${open ? "Hide" : "Show"} tax rules and assumptions for ${e.instrument_name} on ${e.trade_date}`}
                                  onClick={() => setExpandedIncomeKey(open ? null : e.event_id)}
                                  className="p-0.5 rounded-[2px] border border-transparent hover:border-[var(--cv-accent)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)]"
                                >
                                  {open ? <ChevronDown className="w-3.5 h-3.5" aria-hidden /> : <ChevronRight className="w-3.5 h-3.5" aria-hidden />}
                                </button>
                                <span>{ruleText}</span>
                                <span
                                  className={`px-1.5 py-0.5 rounded-[2px] border text-[10px] font-semibold whitespace-nowrap ${evidencePillClass(
                                    rowEvidence(e.rule_evidence, e.rule_status),
                                    false
                                  )}`}
                                >
                                  {evidenceLabel(rowEvidence(e.rule_evidence, e.rule_status), false)}
                                </span>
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
            </div>
          </section>
        </div>
      </div>
    );

};
