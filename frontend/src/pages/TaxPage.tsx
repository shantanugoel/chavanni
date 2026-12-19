import type { ColumnDef } from "@tanstack/react-table";
import { ArrowRight, ChevronDown, ChevronRight, Download, Sparkles, Users } from "lucide-react";
import React, { useContext, useMemo, useState } from "react";
import type { components } from "../api/schema";
import { LedgerChart } from "../charts/LedgerChart";
import { InfoTip } from "../components/common/InfoTip";
import { LedgerTable } from "../components/common/LedgerTable";
import { PanText } from "../components/common/PanText";
import { QualityBadge, QualityUiContext } from "../components/common/QualityBadge";
import { CostEntryForm, type EventEditPayload } from "../components/holdings/HoldingsPanels";
import { formatIndianNumber, Money } from "../components/money/Money";
import { maskPan, maskPanText, panById } from "../lib/pan";
import { qualityExplanation, qualitySummaryText } from "../lib/quality";

type PanDto = components["schemas"]["PanDto"];
type GainsResponse = components["schemas"]["GainsResponse"];
type TaxHarvestResponse = components["schemas"]["TaxHarvestResponse"];
type IncomeResponse = components["schemas"]["IncomeResponse"];
type TaxLabelsResponse = components["schemas"]["TaxLabelsResponse"];
type RealizedGainRowDto = components["schemas"]["RealizedGainRowDto"];
type IncompleteGainRowDto = components["schemas"]["IncompleteGainRowDto"];
type TaxRuleDto = components["schemas"]["TaxRuleDto"];
type QualityDto = components["schemas"]["QualityDto"];

const EVIDENCE_TEXT: Record<string, string> = {
  verified: "Verified",
  supported: "Based on secondary sources",
  unverified: "Not verified",
};

function formatSectionRef(section: string): string {
  const text = section.trim();
  if (!text) return "";
  if (text.toUpperCase() === "IFOS") return "Income from other sources";
  if (/^s\./i.test(text)) return text;
  // Only real section numbers get an "s." prefix (not a Schedule/Rule reference or plain label).
  if (/^\d/.test(text)) return `s.${text}`;
  return text;
}

function plainBucket(bucket: string): string {
  switch (bucket) {
    case "taxable_ifos":
      return "Taxable income";
    case "exempt_s10_34":
      return "Exempt company dividend";
    case "exempt_s10_35":
      return "Exempt fund income";
    case "not_verified_115bbda":
      return "Taxable above ₹10 lakh, not verified";
    case "epf_split":
      return "EPF interest, taxable part";
    case "exempt":
      return "Exempt";
    case "unknown":
      return "Unknown";
    default:
      return bucket.replace(/_/g, " ");
  }
}

function rowEvidence(evidence?: string | null, status?: string | null): string {
  if (evidence === "verified" || evidence === "supported" || evidence === "unverified") {
    return evidence;
  }
  if (status === "verified" || status === "supported" || status === "unverified") {
    return status;
  }
  // Never assume "verified" when no level is recorded.
  return "unverified";
}

function evidencePillClass(evidence: string | null | undefined, unsupported?: boolean): string {
  if (unsupported) {
    return "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]";
  }
  if (!evidence || evidence === "unverified") {
    return "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]";
  }
  if (evidence === "supported") {
    return "border-[var(--cv-gold)]/50 bg-[var(--cv-gold-soft)] text-[var(--cv-gold)]";
  }
  return "border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]";
}

function evidenceLabel(evidence: string | null | undefined, unsupported?: boolean): string {
  if (unsupported) return "Unsupported";
  if (!evidence) return "Not verified";
  return EVIDENCE_TEXT[evidence] ?? "Not verified";
}

function costSourceLabel(source: string | null | undefined): string {
  switch (source) {
    case "actual":
      return "Actual cost paid";
    case "31-Jan-2018 value":
      return "31-Jan-2018 value (grandfathered)";
    case "user-entered":
      return "Cost entered by you";
    case "unknown":
      return "Unknown";
    case "nil":
      return "Nil (bonus shares or units)";
    default:
      return source || "Not recorded";
  }
}

const SaleExpandContext = React.createContext<{
  expandedKey: string | null;
  toggle: (key: string) => void;
}>({ expandedKey: null, toggle: () => {} });

const SaleExpandButton: React.FC<{
  rowKey: string;
  instrumentName: string;
  sellDate: string;
}> = ({ rowKey, instrumentName, sellDate }) => {
  const { expandedKey, toggle } = React.useContext(SaleExpandContext);
  const open = expandedKey === rowKey;
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-controls={`sale-details-${rowKey}`}
      aria-label={`${open ? "Hide" : "Show"} rules, cost source and assumptions for ${instrumentName} sold ${sellDate}`}
      onClick={() => toggle(rowKey)}
      className="p-0.5 rounded-[4px] border border-transparent hover:border-[var(--cv-accent)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)]"
    >
      {open ? (
        <ChevronDown className="w-3.5 h-3.5" aria-hidden />
      ) : (
        <ChevronRight className="w-3.5 h-3.5" aria-hidden />
      )}
    </button>
  );
};

const RuleDetails: React.FC<{
  rules?: TaxRuleDto[];
  assumptions?: string[];
  ruleVersion?: string | null;
  costSource?: string | null;
  unsupported?: boolean;
  upperLimit?: boolean;
  unsupportedNote?: string | null;
  ruleNote?: string | null;
  quality?: QualityDto | null;
  privacy: boolean;
}> = ({
  rules,
  assumptions,
  ruleVersion,
  costSource,
  unsupported,
  upperLimit,
  unsupportedNote,
  ruleNote,
  quality,
  privacy,
}) => {
  const list = rules ?? [];
  const items = assumptions ?? [];
  return (
    <div className="space-y-3 text-[12px] leading-relaxed">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        {ruleVersion && (
          <span className="text-[var(--cv-ink-muted)]">
            Rule version: <span className="font-mono-code">{ruleVersion}</span>
          </span>
        )}
        {costSource && (
          <span className="text-[var(--cv-ink-muted)]">
            Cost source: <strong className="text-[var(--cv-ink)]">{costSourceLabel(costSource)}</strong>
          </span>
        )}
      </div>
      {unsupported && (
        <div className="p-2.5 rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-ink)]">
          <strong>Unsupported{lowerOrUpper(upperLimit)}:</strong>{" "}
          {unsupportedNote || "The app does not compute this rule."}
        </div>
      )}
      {ruleNote && (
        <p className="text-[var(--cv-ink)]">
          <strong>Reading:</strong> {ruleNote}
        </p>
      )}
      {quality && quality.state !== "exact" && (
        <div className="whitespace-pre-line text-[var(--cv-ink-muted)]">
          <strong className="text-[var(--cv-ink)]">Data quality:</strong> {qualityExplanation(quality, privacy)}
        </div>
      )}
      {list.length > 0 && (
        <div className="space-y-1.5">
          <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
            Rules behind this figure
          </div>
          <ul className="space-y-2">
            {list.map((rule) => (
              <li key={rule.id} className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  {rule.section_label && (
                    <span className="font-mono-code text-[11px] px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]">
                      {rule.section_label}
                    </span>
                  )}
                  <span
                    className={`px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border whitespace-nowrap ${evidencePillClass(
                      rule.evidence,
                      rule.unsupported
                    )}`}
                  >
                    {rule.evidence_label || evidenceLabel(rule.evidence, rule.unsupported)}
                  </span>
                  {rule.rate && (
                    <span className="text-[11px] text-[var(--cv-ink-muted)]">{rule.rate}</span>
                  )}
                </div>
                <p className="text-[var(--cv-ink)]">{rule.sentence}</p>
                <a
                  href={`https://github.com/shantanugoel/chavanni/blob/main/${rule.anchor}`}
                  target="_blank"
                  rel="noreferrer"
                  className="text-[10.5px] text-[var(--cv-accent)] underline break-all"
                >
                  {rule.anchor}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
      {items.length > 0 && (
        <div>
          <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
            Assumptions
          </div>
          <ul className="list-disc pl-4 space-y-0.5 text-[var(--cv-ink)]">
            {items.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};

function lowerOrUpper(upperLimit?: boolean): string {
  return upperLimit ? " · upper limit" : "";
}
type HarvestSuggestionDto = components["schemas"]["HarvestSuggestionDto"];
type HarvestLeftOutDto = components["schemas"]["HarvestLeftOutDto"];


export interface TaxPageProps {
  pans: PanDto[];
  /** Opaque `pan_id` of the PAN in scope ("" for the family). */
  selectedPan: string;
  onSelectPan: (panId: string) => void;
  availableFys: string[];
  selectedFy: string;
  onSelectFy: (fy: string) => void;
  gains: GainsResponse | null;
  harvest: TaxHarvestResponse | null;
  income: IncomeResponse | null;
  taxLabels: TaxLabelsResponse | null;
  privacy: boolean;
  themeKey: string;
  /** Saves a cost and purchase date for the event that opened a lot (PATCH /api/events/{id}). */
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  /** Opens the holding panel (with the tax-class chooser) for a fund on a sale row. */
  onOpenTaxClass: (instrumentId: number) => void;
}

function fmtCompactInrAxis(val: number, privacy: boolean): string {
  if (privacy) return "₹••••";
  const abs = Math.abs(val);
  if (abs >= 1e7) return `₹${(abs / 1e7).toFixed(1)}Cr`;
  if (abs >= 1e5) return `₹${(abs / 1e5).toFixed(1)}L`;
  if (abs >= 1e3) return `₹${(abs / 1e3).toFixed(0)}K`;
  return `₹${abs.toFixed(0)}`;
}

function plainTaxNote(note: string): string {
  return note.replace(/\s*\(docs\/[^)]+\)/g, "").trim();
}

function trimUnits(val: string): string {
  if (!val.includes(".")) return val;
  const trimmed = val.replace(/0+$/, "").replace(/\.$/, "");
  return trimmed === "" || trimmed === "-0" ? "0" : trimmed;
}

function unitsLabel(val: string): string {
  const trimmed = trimUnits(val);
  return trimmed === "1" ? "1 unit" : `${trimmed} units`;
}

function HarvestSuggestionCard({
  c,
  privacy,
}: {
  c: HarvestSuggestionDto;
  privacy: boolean;
}) {
  return (
    <div className="cv-card p-3 sm:p-4 space-y-2">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-semibold break-words">{c.instrument_name}</div>
          <div className="text-[11px] text-[var(--cv-ink-muted)] break-words">
            {c.account_label} · sale {c.sale_date}
          </div>
        </div>
        <div className="text-right">
          <div className="text-[11px] uppercase tracking-wider text-[var(--cv-ink-muted)]">
            Total result
          </div>
          <div className="text-[15px] font-semibold">
            <Money value={c.total_gain} privacy={privacy} signed showArrow />
          </div>
        </div>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-[12px]">
        <div>
          <div className="text-[11px] text-[var(--cv-ink-muted)]">Sell (oldest units first)</div>
          <div className="font-medium">{unitsLabel(c.units)}</div>
          <div className="text-[11px] text-[var(--cv-ink-muted)]">
            at <Money value={c.price} privacy={privacy} decimals={2} />
            {c.price_date !== c.sale_date ? ` (price ${c.price_date})` : ""}
          </div>
        </div>
        <div>
          <div className="text-[11px] text-[var(--cv-ink-muted)]">Short term</div>
          <Money value={c.short_term_gain} privacy={privacy} signed showArrow />
        </div>
        <div>
          <div className="text-[11px] text-[var(--cv-ink-muted)]">Long term</div>
          <Money value={c.long_term_gain} privacy={privacy} signed showArrow />
        </div>
      </div>
      {Number(c.bonus_stripping_adjustment || 0) > 0 && (
        <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
          Includes <Money value={c.bonus_stripping_adjustment} privacy={privacy} decimals={2} />{" "}
          tax cost added by the bonus-stripping rule (already in the gains above).
        </div>
      )}
      {(c.section_labels ?? []).length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="text-[var(--cv-ink-muted)]">Sections:</span>
          {(c.section_labels ?? []).map((label) => (
            <span
              key={label}
              className="font-mono-code px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            >
              {label}
            </span>
          ))}
          <span
            className={`px-1.5 py-0.5 rounded-[4px] border text-[10px] font-semibold whitespace-nowrap ${evidencePillClass(
              rowEvidence(c.rule_evidence),
              false
            )}`}
          >
            {evidenceLabel(rowEvidence(c.rule_evidence), false)}
          </span>
        </div>
      )}
      <div>
        <QualityBadge
          quality={c.quality}
          subject={`Harvest suggestion ${c.instrument_name}`}
          compact
        />
      </div>
      {((c.rules ?? []).length > 0 || (c.assumptions ?? []).length > 0) && (
        <details className="text-[12px]">
          <summary className="cursor-pointer text-[var(--cv-accent)] font-semibold">
            Rules, sections &amp; assumptions
          </summary>
          <div className="mt-2 p-2.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]">
            <RuleDetails
              rules={c.rules}
              assumptions={c.assumptions}
              quality={c.quality}
              privacy={privacy}
            />
          </div>
        </details>
      )}
      {c.warnings.length > 0 && (
        <ul className="space-y-1 text-[11.5px] leading-snug text-[var(--cv-warning)]">
          {c.warnings.map((w) => (
            <li key={w.code}>{w.message}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function HarvestLeftOutCard({ e }: { e: HarvestLeftOutDto }) {
  const hasLocks = e.locked_units && Number(e.locked_units) > 0;
  return (
    <div className="cv-card p-3 sm:p-4 space-y-1.5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-semibold break-words">{e.instrument_name}</div>
          <div className="text-[11px] text-[var(--cv-ink-muted)] break-words">
            {e.account_label}
          </div>
        </div>
        <div className="text-right text-[12px] whitespace-nowrap">
          {unitsLabel(e.units)}
        </div>
      </div>
      {hasLocks && (
        <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
          Locked ELSS: {unitsLabel(e.locked_units || "0")}
          {e.unlocks_on && e.unlocks_last_on && e.unlocks_on !== e.unlocks_last_on
            ? ` · unlock from ${e.unlocks_on} to ${e.unlocks_last_on}`
            : e.unlocks_on
            ? ` · unlock on ${e.unlocks_on}`
            : ""}
        </div>
      )}
      <ul className="space-y-1 text-[12px] leading-snug">
        {e.reasons.map((r) => (
          <li key={`${r.code}-${r.message}`}>{r.message}</li>
        ))}
      </ul>
    </div>
  );
}

export const TaxPage: React.FC<TaxPageProps> = ({
  pans,
  selectedPan,
  onSelectPan,
  availableFys,
  selectedFy,
  onSelectFy,
  gains,
  harvest,
  income,
  taxLabels: loadedTaxLabels,
  privacy,
  themeKey,
  onEditEvent,
  onOpenTaxClass,
}) => {
  // Labels still loading for a newly picked year must not show the previous year's rates.
  const taxLabels = loadedTaxLabels?.fy === selectedFy ? loadedTaxLabels : null;
  const qualityUi = useContext(QualityUiContext);
  const [tab, setTab] = useState<"realized" | "harvest" | "income">("realized");
  const [costEntryKey, setCostEntryKey] = useState<string | null>(null);
  const [costEntryBusy, setCostEntryBusy] = useState(false);
  const [expandedSaleKey, setExpandedSaleKey] = useState<string | null>(null);
  const [expandedIncomeKey, setExpandedIncomeKey] = useState<number | null>(null);
  const [expandedSpecKey, setExpandedSpecKey] = useState<string | null>(null);
  const scopedPan = panById(pans, selectedPan);
  const scopeName = scopedPan ? maskPanText(scopedPan.label) : "this PAN";

  const incomeChartOption = useMemo(
    () => (tokens: ReturnType<typeof import("../charts/theme").readChartTokens>) => {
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

  const realizedColumns = useMemo<ColumnDef<RealizedGainRowDto, unknown>[]>(
    () => [
      {
        accessorKey: "sell_date",
        header: "Sell date",
        cell: ({ row }) => {
          const r = row.original;
          const rowKey = `${r.sell_event_id}-${r.lot_id}`;
          return (
            <span className="inline-flex items-center gap-1 whitespace-nowrap">
              <SaleExpandButton
                rowKey={rowKey}
                instrumentName={r.instrument_name}
                sellDate={r.sell_date}
              />
              <span className="font-mono-code text-[12px]">{r.sell_date}</span>
            </span>
          );
        },
      },
      {
        accessorKey: "acq_date",
        header: "Acq date",
        cell: ({ row }) => (
          <span className="font-mono-code text-[12px] whitespace-nowrap">
            {row.original.acq_date}
          </span>
        ),
      },
      {
        accessorKey: "instrument_name",
        header: "Instrument",
        cell: ({ row }) => {
          const r = row.original;
          return (
            <div>
              <div className="font-semibold">{r.instrument_name}</div>
              {(r.kind === "mutual_fund" || r.kind === "etf" || (r.isin ?? "").startsWith("INF")) && (
                <button
                  type="button"
                  onClick={() => onOpenTaxClass(r.instrument_id)}
                  className="mt-0.5 text-[10.5px] font-semibold text-[var(--cv-accent)] hover:underline"
                  aria-label={`Tax class for ${r.instrument_name}`}
                >
                  Tax class…
                </button>
              )}
              <div className="text-[11px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1.5">
                <span>
                  {r.holding_days}d · {r.term}
                  {r.holding_from !== r.acq_date && <> · from {r.holding_from}</>}
                </span>
                <QualityBadge quality={r.quality} subject={`Sale of ${r.instrument_name} on ${r.sell_date}`} compact />
                {r.scheme_basis_source === "user" && (
                  <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] text-[10px] font-semibold">
                    Class set by you
                  </span>
                )}
                {r.bonus_stripping_loss_ignored !== "0.00" && (
                  <span className="inline-flex items-center gap-1 text-[10.5px]">
                    Loss ignored{" "}
                    <Money value={r.bonus_stripping_loss_ignored} privacy={privacy} decimals={2} />
                  </span>
                )}
                {r.bonus_stripping_cost_adjustment !== "0.00" && (
                  <span className="inline-flex items-center gap-1 text-[10.5px]">
                    Bonus cost +{" "}
                    <Money value={r.bonus_stripping_cost_adjustment} privacy={privacy} decimals={2} />
                  </span>
                )}
                {r.bonus_stripping_unallocated_loss !== "0.00" && (
                  <span className="inline-flex items-center gap-1 text-[10.5px]">
                    Loss ignored, not added to a lot — check cost by hand (
                    <Money
                      value={r.bonus_stripping_unallocated_loss}
                      privacy={privacy}
                      decimals={2}
                    />
                    )
                  </span>
                )}
                {r.grandfathered && (
                  <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded-[4px] border border-[var(--cv-gold)]/45 bg-[var(--cv-gold-soft)] text-[var(--cv-gold)] text-[10px] font-semibold">
                    2018 Grandfathered
                    <InfoTip term="GRANDFATHERING" />
                  </span>
                )}
                {(r.fmv_2018_source === "user" ||
                  (r.rule_note ?? "").toLowerCase().includes("entered by you")) && (
                  <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded-[4px] border border-[var(--cv-gold)]/45 bg-[var(--cv-gold-soft)] text-[var(--cv-gold)] text-[10px] font-semibold">
                    2018 value entered by you
                  </span>
                )}
              </div>
            </div>
          );
        },
      },
      {
        accessorKey: "section",
        header: "Section",
        cell: ({ row }) => {
          const r = row.original;
          return (
            <div className="flex flex-col items-start gap-1">
              <span className="font-mono-code text-[11px] px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] whitespace-nowrap">
                {r.section_label ?? r.section}
              </span>
              <span
                className={`px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border whitespace-nowrap ${evidencePillClass(
                  r.rule_evidence,
                  r.unsupported
                )}`}
              >
                {evidenceLabel(r.rule_evidence, r.unsupported)}
              </span>
            </div>
          );
        },
      },
      {
        id: "units",
        accessorFn: (r) => Number(r.units),
        header: "Units",
        cell: ({ row }) => Number(row.original.units).toFixed(3),
      },
      {
        id: "cost_of_acquisition",
        accessorFn: (r) => Number(r.cost_of_acquisition),
        header: "Cost (₹)",
        cell: ({ row }) => (
          <Money value={row.original.cost_of_acquisition} privacy={privacy} decimals={2} />
        ),
      },
      {
        id: "sale_consideration",
        accessorFn: (r) => Number(r.sale_consideration),
        header: "Proceeds (₹)",
        cell: ({ row }) => (
          <Money value={row.original.sale_consideration} privacy={privacy} decimals={2} />
        ),
      },
      {
        id: "gain",
        accessorFn: (r) => Number(r.gain),
        header: "Gain (₹)",
        cell: ({ row }) => (
          <div className="flex flex-col items-end gap-0.5">
            <span className="font-semibold">
              <Money value={row.original.gain} privacy={privacy} decimals={2} signed showArrow />
            </span>
            {row.original.unsupported && (
              <span className="text-[10px] font-semibold text-[var(--cv-warning)] whitespace-nowrap">
                Unsupported{row.original.upper_limit ? " · upper limit" : ""}
              </span>
            )}
          </div>
        ),
      },
    ],
    [privacy, onOpenTaxClass]
  );

  const renderPanPicker = () => (
    <div className="cv-card p-6 max-w-2xl space-y-4">
      <div className="flex items-start gap-3">
        <div className="w-9 h-9 rounded-[8px] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] flex items-center justify-center shrink-0">
          <Users className="w-4 h-4" />
        </div>
        <div className="space-y-1">
          <h2 className="text-[17px] font-semibold flex items-center gap-1.5">
            <span>Select a Family Member (PAN)</span>
            <InfoTip term="SEC_112A" explanation={taxLabels?.ltcg_112a_note} />
          </h2>
          <p className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed">
            Indian capital gains exemptions — including the equity LTCG allowance (
            {taxLabels?.ltcg_112a_exemption_label ?? "unknown"}) — apply independently per PAN.
            Choose a family member to view realized gains and tax-harvesting headroom for FY{" "}
            {selectedFy || "unknown"}.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
        {pans.map((p) => (
          <button
            key={p.pan_id}
            type="button"
            onClick={() => onSelectPan(p.pan_id)}
            className="p-3.5 rounded-[8px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] hover:border-[var(--cv-accent)] hover:bg-[var(--cv-accent-soft)]/30 text-left transition-colors group"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold text-[14px] text-[var(--cv-ink)]">
                {maskPanText(p.label)}
              </span>
              {p.is_primary && (
                <span className="px-1.5 py-0.5 rounded-[4px] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[10px] font-semibold">
                  Primary
                </span>
              )}
            </div>
            <div
              className="font-mono-code text-[12px] text-[var(--cv-ink-muted)] mt-1"
              aria-label="PAN hidden"
            >
              {maskPan(p.pan)}
            </div>
            <div className="mt-2.5 text-[11.5px] font-semibold text-[var(--cv-accent)] inline-flex items-center gap-1">
              <span>View FY {selectedFy} tax worksheet</span>
              <ArrowRight className="w-3 h-3 group-hover:translate-x-0.5 transition-transform" />
            </div>
          </button>
        ))}
      </div>
    </div>
  );

  const renderIncomeView = () => {
    if (!income) return null;
    const exemptDivVal = Number(income.exempt_dividend || 0);
    const exemptVal = Number(income.exempt_interest || 0);
    const taxableUnknown =
      income.taxable_interest === null && Number(income.taxable_dividend) === 0;
    return (
      <div className="space-y-4">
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
                <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10px] normal-case tracking-normal whitespace-nowrap">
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

        {income.quality.state !== "exact" && (
          <div
            role="status"
            className="p-3 rounded-[8px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12.5px] leading-relaxed text-[var(--cv-ink)] flex flex-wrap items-start gap-2"
          >
            <span className="min-w-0 flex-1">{qualitySummaryText(income.quality, privacy)}</span>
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
                    className={`shrink-0 px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border whitespace-nowrap ${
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
            <div className="cv-card overflow-x-auto">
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
                        No dividend or interest payouts in FY {income.fy}.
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
            <div className="cv-card overflow-x-auto max-h-[340px]">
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
                        No payouts recorded.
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
                              <Money value={e.amount} privacy={privacy} decimals={2} />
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
                                  className="p-0.5 rounded-[4px] border border-transparent hover:border-[var(--cv-accent)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)]"
                                >
                                  {open ? <ChevronDown className="w-3.5 h-3.5" aria-hidden /> : <ChevronRight className="w-3.5 h-3.5" aria-hidden />}
                                </button>
                                <span>{ruleText}</span>
                                <span
                                  className={`px-1.5 py-0.5 rounded-[4px] border text-[10px] font-semibold whitespace-nowrap ${evidencePillClass(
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

  const incompleteRows = gains?.incomplete_rows ?? [];
  const taxUnknown = gains?.tax_quality.state === "unknown";
  const gainsUnknown = gains?.gains_quality.state === "unknown";
  const limitNum = Number(gains?.ltcg_112a_exemption_limit || 0);
  const usedNum = Number(gains?.ltcg_112a_exemption_used || 0);
  const pctUsed = limitNum > 0 ? Math.min(100, (usedNum / limitNum) * 100) : 0;
  // Headroom is the exemption plus losses that new 112A gains would set off first, so it can
  // exceed the exemption itself (e.g. ₹1.75 L after a ₹50,000 net 112A loss).
  const limitLabel = `₹${formatIndianNumber(limitNum, { compact: true })}`;
  const gainsHeadroomNum = Number(gains?.ltcg_112a_headroom || 0);
  const excludedCount = (tab === "harvest" ? harvest?.excluded_sales_count : gains?.excluded_sales_count) ?? 0;
  const excludedLabel = `${excludedCount} sale${excludedCount === 1 ? "" : "s"}`;
  const harvestLimitNum = Number(harvest?.ltcg_112a_limit || limitNum);
  const harvestLimitLabel = `₹${formatIndianNumber(harvestLimitNum, { compact: true })}`;
  const harvestHeadroomNum = Number(harvest?.ltcg_112a_headroom || 0);
  // The asset filter only limits which rows are listed. Totals, tax and headroom are PAN-wide,
  // because the 112A exemption and loss set-off apply across all of a PAN's assets.
  const rowsFiltered =
    tab === "harvest"
      ? !!harvest && harvest.rows_filter !== "all"
      : !!gains && gains.rows_filter !== "all";
  const barTone =
    pctUsed >= 100
      ? "bg-[var(--cv-loss)]"
      : pctUsed >= 80
      ? "bg-[var(--cv-warning)]"
      : "bg-[var(--cv-accent)]";

  const totalHarvestGain = (harvest?.gain_suggestions || []).reduce(
    (s, c) => s + Number(c.total_gain || 0),
    0
  );
  const totalHarvestLoss = (harvest?.loss_suggestions || []).reduce(
    (s, c) => s + Number(c.total_gain || 0),
    0
  );

  return (
    <SaleExpandContext.Provider
      value={{
        expandedKey: expandedSaleKey,
        toggle: (key) =>
          setExpandedSaleKey((prev) => (prev === key ? null : key)),
      }}
    >
    <div className="space-y-4">
      {/* Unified Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-[20px] font-semibold tracking-tight">
            {tab === "income" ? "Dividends & Interest Income" : "Tax & Schedule 112A"}
          </h1>
          <span className="inline-flex items-center gap-1.5 text-[12px] px-2 py-0.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]">
            {scopedPan ? (
              <>
                <span className="font-semibold">{maskPanText(scopedPan.label)}</span>
                <span className="text-[var(--cv-ink-muted)]">PAN</span>
                <PanText pan={scopedPan.pan} privacy={privacy} />
              </>
            ) : (
              <span className="font-mono-code">Family Scope</span>
            )}
          </span>
          <select
            aria-label="Financial Year"
            value={selectedFy}
            onChange={(e) => onSelectFy(e.target.value)}
            className="text-[13px] px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
          >
            {availableFys.map((fy) => (
              <option key={fy} value={fy}>
                FY {fy} (Apr–Mar)
              </option>
            ))}
          </select>
        </div>

        {tab === "income" ? (
          <a
            href={`/api/income.csv?fy=${encodeURIComponent(selectedFy)}${
              selectedPan ? `&pan_id=${encodeURIComponent(selectedPan)}` : ""
            }`}
            download={`chavanni_income_${selectedFy}.csv`}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Export Income CSV</span>
          </a>
        ) : (
          selectedPan && (
            <a
              href={`/api/gains/schedule-112a.csv?fy=${encodeURIComponent(selectedFy)}&pan_id=${encodeURIComponent(selectedPan)}`}
              download={`chavanni_schedule_112a_${selectedFy}.csv`}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold transition-colors"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Export Schedule 112A CSV</span>
            </a>
          )
        )}
      </div>

      {taxLabels && taxLabels.status === "not_verified" && (
        <div
          role="status"
          className="p-3 rounded-[8px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12.5px] leading-relaxed"
        >
          <strong>Tax rate labels for FY {selectedFy || "unknown"} are not verified.</strong>{" "}
          {taxLabels.stcg_111a_note}
        </div>
      )}

      {/* Unified 3-Tab Strip */}
      <div className="flex flex-wrap items-center gap-1 border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface-raised)] p-1 w-fit shadow-[var(--cv-shadow-card)]">
        <button
          type="button"
          onClick={() => setTab("realized")}
          className={`px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
            tab === "realized"
              ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
              : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
          }`}
        >
          {selectedPan ? `Realized gains (${gains?.rows.length || 0})` : "Realized gains & 112A"}
        </button>
        <button
          type="button"
          onClick={() => setTab("harvest")}
          className={`px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
            tab === "harvest"
              ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
              : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
          }`}
        >
          Tax harvesting
        </button>
        <button
          type="button"
          onClick={() => setTab("income")}
          className={`px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
            tab === "income"
              ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
              : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
          }`}
        >
          Dividends &amp; Interest ({income?.events.length || 0})
        </button>
      </div>

      {selectedPan && tab !== "income" && gains && gains.tax_quality.state !== "exact" && (
        <div
          role="status"
          className="p-3 rounded-[8px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12.5px] leading-relaxed text-[var(--cv-ink)]"
        >
          {qualitySummaryText(gains.tax_quality, privacy)}
        </div>
      )}

      {/* Exemption Summary Strip (when single PAN & gains/harvest tabs) */}
      {selectedPan && tab !== "income" && gains && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 items-start">
          <div className="cv-card p-4 space-y-1.5 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.ltcg_112a_label ?? "Equity LTCG"}</span>
              <InfoTip term="SEC_112A" explanation={taxLabels?.ltcg_112a_note} />
            </div>
            <div className="text-[19px] font-semibold flex flex-wrap items-center gap-1.5">
              <Money
                value={gainsUnknown || taxUnknown ? null : gains.ltcg_112a_gain}
                privacy={privacy}
                signed
                showArrow
              />
              <QualityBadge
                quality={gains.tax_quality}
                subject="Equity LTCG (112A)"
                compact
              />
            </div>
            <div className="h-2 rounded-full bg-[var(--cv-surface-sunken)] overflow-hidden">
              <div
                className={`h-full transition-all ${barTone}`}
                style={{ width: `${gainsUnknown || taxUnknown ? 0 : pctUsed}%` }}
              />
            </div>
            {taxUnknown || gains.ltcg_112a_headroom == null ? (
              <div className="text-[11px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1">
                <span>
                  Tax-free room left: <Money value={null} privacy={privacy} />
                </span>
                <QualityBadge
                  quality={gains.tax_quality}
                  subject="Tax-free 112A room"
                  compact
                />
              </div>
            ) : (
              <>
                <div className="text-[11px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1">
                  <span>
                    Tax-free room left:{" "}
                    <Money value={gains.ltcg_112a_headroom} privacy={privacy} />
                  </span>
                  <QualityBadge
                    quality={gains.tax_quality}
                    subject="Tax-free 112A room"
                    compact
                  />
                </div>
                <div className="text-[11px] text-[var(--cv-ink-muted)]">
                  {gainsHeadroomNum > limitNum
                    ? `${limitLabel} exemption plus losses that new gains offset first`
                    : gainsHeadroomNum <= 0
                    ? "New 112A gains would add to the estimated tax"
                    : `Yearly exemption: ${limitLabel}`}
                </div>
              </>
            )}
          </div>

          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.stcg_111a_label ?? "Equity STCG"}</span>
              <InfoTip term="SEC_111A" explanation={taxLabels?.stcg_111a_note} />
            </div>
            <div className="text-[19px] font-semibold flex flex-wrap items-center gap-1.5">
              <Money
                value={gainsUnknown || taxUnknown ? null : gains.stcg_111a_gain}
                privacy={privacy}
                signed
                showArrow
              />
              <QualityBadge
                quality={gains.gains_quality}
                subject="Equity STCG (111A)"
                compact
              />
            </div>
            <div className="text-[11px] text-[var(--cv-ink-muted)]">
              Est. tax:{" "}
              <Money
                value={taxUnknown ? null : gains.estimated_stcg_111a_tax}
                privacy={privacy}
              />
            </div>
          </div>

          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.debt_50aa_label ?? "Debt / specified funds (Slab)"}</span>
              <InfoTip term="SEC_50AA" explanation={taxLabels?.debt_50aa_note} />
            </div>
            <div className="text-[19px] font-semibold flex flex-wrap items-center gap-1.5">
              <Money
                value={gainsUnknown || taxUnknown ? null : gains.stcg_slab_gain}
                privacy={privacy}
                signed
                showArrow
              />
              <QualityBadge
                quality={gains.gains_quality}
                subject="Debt / 50AA gains"
                compact
              />
            </div>
            <div className="text-[11px] text-[var(--cv-ink-muted)]">
              {taxLabels?.ltcg_112_label ?? "Other LTCG"}:{" "}
              <Money value={taxUnknown ? null : gains.ltcg_112_gain} privacy={privacy} />
            </div>
          </div>

          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
              Est. CG Tax (all capital gains)
            </div>
            <div className="text-[19px] font-semibold flex flex-wrap items-center gap-1.5">
              <Money
                value={
                  taxUnknown
                    ? null
                    : Number(gains.estimated_ltcg_112a_tax) +
                      Number(gains.estimated_stcg_111a_tax) +
                      Number(gains.estimated_ltcg_112_tax)
                }
                privacy={privacy}
              />
              <QualityBadge
                quality={gains.tax_quality}
                subject="Estimated capital gains tax"
                compact
              />
            </div>
            <div className="text-[11px] text-[var(--cv-ink-muted)]">
              Taxable 112A:{" "}
              <Money value={taxUnknown ? null : gains.ltcg_112a_taxable} privacy={privacy} />
            </div>
            <div className="text-[11px] text-[var(--cv-ink-muted)] flex flex-wrap items-center gap-1.5">
              <span>Losses set off lowest-taxed first</span>
              <span className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]">
                Not verified
              </span>
              <InfoTip label="Loss set-off order" explanation={gains.loss_set_off_note} />
            </div>
            {(gains.estimate_leaves_out ?? []).length > 0 && (
              <div className="mt-2 pt-2 border-t border-[var(--cv-rule)] text-[11px] text-[var(--cv-ink-muted)]">
                <div className="font-semibold text-[var(--cv-ink)] mb-1">
                  What this estimate leaves out
                </div>
                <ul className="list-disc pl-4 space-y-0.5">
                  {(gains.estimate_leaves_out ?? []).map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
      )}

      {selectedPan && tab !== "income" && rowsFiltered && (
        <p className="text-[12px] text-[var(--cv-ink-muted)]">
          The asset filter only limits the rows listed below. Totals, the speculative total,
          estimated tax and tax-free room cover all of this PAN&apos;s assets.
        </p>
      )}

      {tab === "income" && renderIncomeView()}

      {tab !== "income" && !selectedPan && renderPanPicker()}

      {tab === "realized" && selectedPan && gains && (
        <LedgerTable
          data={gains.rows}
          columns={realizedColumns}
          searchPlaceholder="Filter realized disposals…"
          emptyMessage={`No realized disposals for ${scopeName} in FY ${selectedFy}.`}
          numericColumnIds={["units", "cost_of_acquisition", "sale_consideration", "gain"]}
          getRowId={(r) => `${r.sell_event_id}-${r.lot_id}`}
          isRowExpanded={(r) => expandedSaleKey === `${r.sell_event_id}-${r.lot_id}`}
          renderExpandedRow={(r) => {
            const rowKey = `${r.sell_event_id}-${r.lot_id}`;
            return (
              <div id={`sale-details-${rowKey}`}>
                <RuleDetails
                  rules={r.rules}
                  assumptions={r.assumptions}
                  ruleVersion={r.rule_version}
                  costSource={r.cost_source}
                  unsupported={r.unsupported}
                  upperLimit={r.upper_limit}
                  unsupportedNote={r.unsupported_note}
                  ruleNote={r.rule_note}
                  quality={r.quality}
                  privacy={privacy}
                />
              </div>
            );
          }}
          footerRow={
            gains.rows.length > 0 ? (
              <tr>
                <td>Total ({gains.rows.length})</td>
                <td />
                <td />
                <td />
                <td className="num">—</td>
                <td className="num">
                  <Money
                    value={gains.rows.reduce((s, r) => s + Number(r.cost_of_acquisition), 0)}
                    privacy={privacy}
                    decimals={2}
                  />
                </td>
                <td className="num">
                  <Money
                    value={gains.rows.reduce((s, r) => s + Number(r.sale_consideration), 0)}
                    privacy={privacy}
                    decimals={2}
                  />
                </td>
                <td className="num">
                  <Money
                    value={gains.rows.reduce((s, r) => s + Number(r.gain), 0)}
                    privacy={privacy}
                    decimals={2}
                    signed
                    showArrow
                  />
                </td>
              </tr>
            ) : undefined
          }
        />
      )}

      {tab === "realized" && selectedPan && gains && gains.speculative_rows_count > 0 && (
        <section className="space-y-2" aria-labelledby="speculative-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="speculative-heading" className="text-[14px] font-semibold flex flex-wrap items-center gap-2">
              <span>
                Speculative / intraday ({gains.speculative_rows.length}
                {gains.speculative_rows.length !== gains.speculative_rows_count
                  ? ` of ${gains.speculative_rows_count}`
                  : ""}
                )
              </span>
              <span className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]">
                Not verified
              </span>
              <InfoTip term="INTRADAY_SPECULATIVE" />
            </h3>
            <div className="text-[12px] text-[var(--cv-ink-muted)]">
              {rowsFiltered ? "All-assets profit / loss total: " : "Profit / loss total: "}
              <Money value={gains.speculative_gain} privacy={privacy} decimals={2} signed showArrow />
            </div>
          </div>
          <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
            Chavanni matches same-day buys and sells of the same share or ETF in the same account
            before FIFO. No Act, Rule or circular prescribes that matching, so this section is{" "}
            <strong>not verified</strong>. See{" "}
            <a
              href="https://github.com/shantanugoel/chavanni/blob/main/docs/tax-rules.md#intraday-speculative"
              target="_blank"
              rel="noreferrer"
              className="underline text-[var(--cv-accent)]"
            >
              docs/tax-rules.md#intraday-speculative
            </a>
            . Speculation income is taxed at slab rates and is not included in the capital-gains
            estimate above; Chavanni doesn&apos;t know your slab. A speculation loss can be set off
            only against speculation profit, so it never reduces capital gains.
          </p>
          <div className="cv-card overflow-x-auto">
            <table className="cv-ledger-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Instrument</th>
                  <th>Account</th>
                  <th className="num">Units</th>
                  <th className="num">Buy value (₹)</th>
                  <th className="num">Buy fees (₹)</th>
                  <th className="num">Sale value (₹)</th>
                  <th className="num">Sale fees (₹)</th>
                  <th className="num">STT (₹)</th>
                  <th className="num">Gain (₹)</th>
                  <th>Rules</th>
                </tr>
              </thead>
              <tbody>
                {gains.speculative_rows.length === 0 ? (
                  <tr>
                    <td colSpan={11} className="text-center py-4 text-[var(--cv-ink-muted)]">
                      No speculative matches in the selected asset filter.
                    </td>
                  </tr>
                ) : gains.speculative_rows.map((r) => {
                  const specKey = `${r.buy_event_id}-${r.sell_event_id}`;
                  const open = expandedSpecKey === specKey;
                  return (
                    <React.Fragment key={specKey}>
                      <tr>
                        <td className="font-mono-code text-[12px] whitespace-nowrap">{r.sell_date}</td>
                        <td className="font-semibold">{r.instrument_name}</td>
                        <td className="text-[12px]">{r.account_label}</td>
                        <td className="num">{Number(r.units).toFixed(3)}</td>
                        <td className="num">
                          <Money value={r.buy_amount} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.buy_fees} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.sale_amount} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.sale_fees} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money
                            value={Number(r.buy_stt) + Number(r.sale_stt)}
                            privacy={privacy}
                            decimals={2}
                          />
                        </td>
                        <td className="num font-semibold">
                          <Money value={r.gain} privacy={privacy} decimals={2} signed showArrow />
                        </td>
                        <td className="text-[11.5px] whitespace-nowrap">
                          <button
                            type="button"
                            aria-expanded={open}
                            aria-controls={`spec-details-${specKey}`}
                            aria-label={`${open ? "Hide" : "Show"} tax rules, cost source and assumptions for ${r.instrument_name} on ${r.sell_date}`}
                            onClick={() => setExpandedSpecKey(open ? null : specKey)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)] text-[11px] font-semibold"
                          >
                            {open ? <ChevronDown className="w-3 h-3" aria-hidden /> : <ChevronRight className="w-3 h-3" aria-hidden />}
                            Rules
                          </button>
                        </td>
                      </tr>
                      {open && (
                        <tr className="cv-expanded-row">
                          <td colSpan={11}>
                            <div id={`spec-details-${specKey}`} className="cv-expanded-cell">
                              <RuleDetails
                                rules={r.rules}
                                assumptions={r.assumptions}
                                costSource={r.cost_source}
                                privacy={privacy}
                              />
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
              {gains.speculative_rows.length > 0 && (
                <tfoot>
                  <tr>
                    <td>Total ({gains.speculative_rows.length})</td>
                    <td />
                    <td />
                    <td className="num">—</td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.buy_amount), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.buy_fees), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.sale_amount), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.sale_fees), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce(
                          (s, r) => s + Number(r.buy_stt) + Number(r.sale_stt),
                          0
                        )}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.gain), 0)}
                        privacy={privacy}
                        decimals={2}
                        signed
                        showArrow
                      />
                    </td>
                    <td />
                  </tr>
                </tfoot>
              )}
            </table>
          </div>
          <p className="text-[11.5px] text-[var(--cv-ink-muted)]">
            Gain (₹) is before STT; STT is shown separately and is never deducted from this gain
            (same convention as capital-gains rows).
          </p>
        </section>
      )}

      {tab === "realized" && selectedPan && incompleteRows.length > 0 && (
        <section className="space-y-2" aria-labelledby="needs-cost-heading">
          <h3 id="needs-cost-heading" className="text-[14px] font-semibold">
            Sales that need a cost, date, price or earlier purchase ({incompleteRows.length})
          </h3>
          <ul className="cv-card divide-y divide-[var(--cv-rule)]">
            {incompleteRows.map((r: IncompleteGainRowDto) => {
              const key = `${r.sell_event_id}-${r.lot_id}`;
              const open = costEntryKey === key && !!r.lot_event;
              const sgbProblem = (r.quality_reasons ?? []).includes("sgb_maturity_unknown");
              const needsCost =
                r.status === "needs_cost" ||
                r.status === "needs_purchase_date" ||
                r.status === "needs_cost_and_purchase_date" ||
                r.status === "needs_sgb_details_and_cost";
              return (
                <li key={key} className="p-3 space-y-2">
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                    <div className="min-w-[12rem] flex-1">
                      <div className="font-semibold text-[13px]">{r.instrument_name}</div>
                      <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
                        Sold <span className="font-mono-code">{r.sell_date}</span> · {r.account_label}
                        {r.acq_date ? ` · bought ${r.acq_date}` : ""}
                      </div>

                    </div>
                    <div className="text-[12.5px] tabular-nums text-right">
                      <div>{Number(r.units).toFixed(3)} units</div>
                      <div className="text-[var(--cv-ink-muted)]">
                        Proceeds{" "}
                        {r.sale_consideration == null ? (
                          <span title="The depository statement lists no price">unknown</span>
                        ) : (
                          <Money value={r.sale_consideration} privacy={privacy} decimals={2} />
                        )}
                      </div>
                    </div>
                    {r.unsupported && (
                      <span className="px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] whitespace-nowrap">
                        {r.status === "nps_tax_unsupported"
                          ? r.unsupported_note || "NPS tax isn't supported yet"
                          : `Unsupported${r.upper_limit ? " · upper limit" : ""}`}
                      </span>
                    )}
                    <QualityBadge
                      quality={r.quality}
                      subject={`Sale of ${r.instrument_name} on ${r.sell_date}`}
                    />
                    {r.status === "needs_earlier_purchase" ? (
                      <span className="text-[11.5px] text-[var(--cv-ink-muted)] max-w-[14rem]">
                        Import the earlier statement or add the purchase in Holdings
                      </span>
                    ) : r.status === "needs_sale_price" && !sgbProblem ? (
                      <span className="text-[11.5px] text-[var(--cv-ink-muted)] max-w-[14rem]">
                        Import your broker&apos;s tradebook for the price
                      </span>
                    ) : (
                      <div className="flex flex-wrap items-center gap-2">
                        {sgbProblem && (
                          <button
                            type="button"
                            onClick={() => qualityUi.navigate?.(`/holdings?instrument=${r.instrument_id}`)}
                            className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)] text-[12px] font-semibold whitespace-nowrap"
                          >
                            Enter SGB details
                          </button>
                        )}
                        {needsCost && r.lot_event && (
                          <button
                            type="button"
                            onClick={() => setCostEntryKey(open ? null : key)}
                            aria-expanded={open}
                            className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] hover:border-[var(--cv-accent)] text-[12px] font-semibold whitespace-nowrap"
                          >
                            Enter cost &amp; date
                          </button>
                        )}
                        {!sgbProblem && !needsCost && r.lot_event && (
                          <span className="text-[11.5px] text-[var(--cv-ink-muted)]">Check this row</span>
                        )}
                        {!sgbProblem && !r.lot_event && r.status !== "needs_earlier_purchase" && (
                          <span className="text-[11.5px] text-[var(--cv-ink-muted)]">Enter it in Holdings</span>
                        )}
                      </div>
                    )}
                  </div>
                  {open && r.lot_event && (
                    <CostEntryForm
                      event={r.lot_event}
                      privacy={privacy}
                      busy={costEntryBusy}
                      onCancel={() => setCostEntryKey(null)}
                      onSubmit={async (payload) => {
                        setCostEntryBusy(true);
                        try {
                          await onEditEvent(r.lot_event!.id, payload);
                          setCostEntryKey(null);
                        } finally {
                          setCostEntryBusy(false);
                        }
                      }}
                    />
                  )}
                  <details className="text-[12px]">
                    <summary className="cursor-pointer text-[var(--cv-accent)] font-semibold">
                      Rules, cost source &amp; assumptions
                    </summary>
                    <div className="mt-2 p-2.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]">
                      <RuleDetails
                        rules={r.rules}
                        assumptions={r.assumptions}
                        costSource={r.cost_source}
                        unsupported={r.unsupported}
                        upperLimit={r.upper_limit}
                        unsupportedNote={r.unsupported_note}
                        ruleNote={r.quality_note}
                        quality={r.quality}
                        privacy={privacy}
                      />
                    </div>
                  </details>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {tab === "harvest" && selectedPan && harvest && (
        <div className="space-y-4">
          <div className="cv-card p-4 bg-[var(--cv-accent-soft)]/35 border-[var(--cv-accent)]/30 flex items-start gap-3">
            <Sparkles className="w-4 h-4 text-[var(--cv-accent)] shrink-0 mt-0.5" />
            <div className="text-[12.5px] text-[var(--cv-ink)] leading-relaxed min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <strong>Harvesting options to discuss:</strong>
                <QualityBadge
                  quality={harvest.quality}
                  subject="Tax harvesting and tax-free room"
                />
              </div>{" "}
              {harvest.year_note ? (
                <>{harvest.year_note}</>
              ) : harvest.ltcg_112a_headroom == null ? (
                <>
                  The tax-free room left for long-term equity gains in FY {selectedFy} is unknown:{" "}
                  {excludedLabel} this year need{excludedCount === 1 ? "s" : ""} a cost, purchase
                  date or earlier purchase on record, and each may be a gain or a loss. Resolve them
                  on the Realized gains tab. Until then no gain suggestions are listed, because
                  selling could add to the tax.
                </>
              ) : harvestHeadroomNum <= 0 ? (
                <>
                  The yearly tax-free limit for long-term equity gains ({harvestLimitLabel}) in FY{" "}
                  {selectedFy} is already used by earlier gains, so selling at a gain would raise
                  the estimated tax.
                </>
              ) : (
                <>
                  At recorded prices, selling up to about{" "}
                  <strong className="text-[var(--cv-accent)]">
                    <Money value={harvest.ltcg_112a_headroom} privacy={privacy} />
                  </strong>{" "}
                  of further long-term equity gains in FY {selectedFy} fits within this year's
                  tax-free limit ({harvestLimitLabel}) without raising the estimated tax.{" "}
                  {harvestHeadroomNum > harvestLimitNum
                    ? "This includes realised losses that new gains would offset first."
                    : ""}{" "}
                  Each suggestion is one option to discuss with a tax adviser, not advice.
                </>
              )}
              {harvest.ltcg_112a_headroom != null && harvest.estimate_note && (
                <p className="mt-1.5 text-[var(--cv-warning)]">{plainTaxNote(harvest.estimate_note)}</p>
              )}
              {harvest.quality.state !== "exact" && (
                <p className="mt-1.5 text-[var(--cv-warning)] whitespace-pre-line">
                  {qualitySummaryText(harvest.quality, privacy)}
                </p>
              )}
              {harvest.option_note && (
                <p className="mt-1.5 text-[11.5px] text-[var(--cv-ink-muted)]">
                  {harvest.option_note}
                </p>
              )}
              {harvest.separate_lists_note && (
                <p className="mt-1.5 text-[11.5px] text-[var(--cv-ink-muted)]">
                  {harvest.separate_lists_note}
                </p>
              )}
            </div>
          </div>

          {!harvest.year_note && (
            <>
              <section className="space-y-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <h2 className="text-[14px] font-semibold">
                    Gain suggestions to discuss ({harvest.gain_suggestions.length})
                  </h2>
                  <span className="text-[12px] text-[var(--cv-ink-muted)]">
                    Total: <Money value={totalHarvestGain} privacy={privacy} signed />
                  </span>
                </div>
                {harvest.gain_suggestions.length === 0 ? (
                  <div className="cv-card p-5 text-center text-[12.5px] text-[var(--cv-ink-muted)] whitespace-normal">
                    {harvest.ltcg_112a_headroom == null
                      ? "Tax-free room unknown until every sale has a cost, date, price or earlier purchase, so no gain suggestions are listed."
                      : harvestHeadroomNum <= 0
                      ? "No tax-free room left, so no gain suggestions are listed."
                      : "No gain options to discuss at recorded prices."}
                  </div>
                ) : (
                  <div className="space-y-2">
                    {harvest.gain_suggestions.map((c) => (
                      <HarvestSuggestionCard
                        key={`${c.account_id}-${c.instrument_id}`}
                        c={c}
                        privacy={privacy}
                      />
                    ))}
                  </div>
                )}
              </section>

              <section className="space-y-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <h2 className="text-[14px] font-semibold">
                    Loss suggestions to discuss ({harvest.loss_suggestions.length})
                  </h2>
                  <span className="text-[12px] text-[var(--cv-ink-muted)]">
                    Total: <Money value={totalHarvestLoss} privacy={privacy} signed />
                  </span>
                </div>
                {harvest.loss_offset_note && (
                  <p className="text-[12px] text-[var(--cv-warning)]">{harvest.loss_offset_note}</p>
                )}
                {harvest.loss_suggestions.length === 0 ? (
                  <div className="cv-card p-5 text-center text-[12.5px] text-[var(--cv-ink-muted)] whitespace-normal">
                    No loss options to discuss at recorded prices.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {harvest.loss_suggestions.map((c) => (
                      <HarvestSuggestionCard
                        key={`${c.account_id}-${c.instrument_id}`}
                        c={c}
                        privacy={privacy}
                      />
                    ))}
                  </div>
                )}
              </section>

              <section className="space-y-2">
                <h2 className="text-[14px] font-semibold">
                  Left out, with the reason ({harvest.left_out.length})
                </h2>
                {harvest.left_out.length === 0 ? (
                  <div className="cv-card p-5 text-center text-[12.5px] text-[var(--cv-ink-muted)] whitespace-normal">
                    Every holding with units is either listed as an option or has nothing left out.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {harvest.left_out.map((e) => (
                      <HarvestLeftOutCard
                        key={`${e.account_id}-${e.instrument_id}`}
                        e={e}
                      />
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
        </div>
      )}

      <footer className="text-[12px] text-[var(--cv-ink-muted)] pt-3 border-t border-[var(--cv-rule)]">
        Estimate only. Known gaps may affect these figures.{" "}
        {taxLabels?.rules_disclaimer ||
          gains?.rules_disclaimer ||
          income?.rules_disclaimer ||
          "No chartered accountant (CA) or other tax professional has reviewed these rules; the figures are estimates."}
      </footer>
    </div>
    </SaleExpandContext.Provider>
  );
};
