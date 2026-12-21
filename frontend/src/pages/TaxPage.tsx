import React, { useEffect, useState } from "react";
import type { components } from "../api/schema";
import { InfoTip } from "../components/common/InfoTip";
import { PanText } from "../components/common/PanText";
import { QualityBadge } from "../components/common/QualityBadge";
import { Money, formatIndianNumber } from "../components/money/Money";
import { SaleExpandContext } from "../components/tax/RuleDetails";
import { TaxHarvestTab } from "../components/tax/TaxHarvestTab";
import { TaxIncomeView } from "../components/tax/TaxIncomeView";
import { TaxPanPicker } from "../components/tax/TaxPanPicker";
import { TaxRealizedTab } from "../components/tax/TaxRealizedTab";
import type { EventEditPayload } from "../lib/eventEdit";
import { maskPanText, panById } from "../lib/pan";
import { qualityBrief } from "../lib/quality";
import { Badge } from "../components/ui/Badge";
import { ButtonLink } from "../components/ui/Button";
import { Select } from "../components/ui/Field";
import { SegmentedControl } from "../components/ui/SegmentedControl";
import { DownloadIcon } from "../components/ui/icons";
import { Meter } from "../components/ui/Meter";

type PanDto = components["schemas"]["PanDto"];
type GainsResponse = components["schemas"]["GainsResponse"];
type TaxHarvestResponse = components["schemas"]["TaxHarvestResponse"];
type IncomeResponse = components["schemas"]["IncomeResponse"];
type TaxLabelsResponse = components["schemas"]["TaxLabelsResponse"];

const ExemptionOrderStatus: React.FC<{
  gains: GainsResponse;
  place: "exemption" | "estimated-tax";
  label: string;
}> = ({ gains, place, label }) => {
  if (!gains.exemption_order_note) return null;
  return (
    <div
      data-testid={`exemption-order-${place}`}
      className="text-2xs text-warning flex flex-wrap items-center gap-1.5"
    >
      <span>{label}</span>
      <Badge tone="warning">
        Not verified
      </Badge>
      <InfoTip
        label="Exemption-order reading"
        explanation={gains.exemption_order_note}
      />
    </div>
  );
};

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
  sampleMode?: boolean;
  themeKey: string;
  /** Saves a cost and purchase date for the event that opened a lot (PATCH /api/events/{id}). */
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  /** Opens the holding panel (with the tax-class chooser) for a fund on a sale row. */
  onOpenTaxClass: (instrumentId: number) => void;
  /** Shows an error in the app's normal banner; falls back to an inline alert. */
  onError?: (message: string) => void;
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
  sampleMode = false,
  themeKey,
  onEditEvent,
  onOpenTaxClass,
  onError,
}) => {
  // Labels still loading for a newly picked year must not show the previous year's rates.
  const taxLabels = loadedTaxLabels?.fy === selectedFy ? loadedTaxLabels : null;
  const [tab, setTab] = useState<"realized" | "harvest" | "income">("realized");
  const [costEntryKey, setCostEntryKey] = useState<string | null>(null);
  const [costEntryBusy, setCostEntryBusy] = useState(false);
  const [expandedSaleKey, setExpandedSaleKey] = useState<string | null>(null);
  const [expandedIncomeKey, setExpandedIncomeKey] = useState<number | null>(null);
  const [expandedSpecKey, setExpandedSpecKey] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  // With exactly one person, a person is required here and there is nothing to choose.
  // The Family scope option and picker stay wherever multiple people exist.
  useEffect(() => {
    if (!selectedPan && pans.length === 1) {
      onSelectPan(pans[0].pan_id);
    }
  }, [pans, selectedPan, onSelectPan]);
  const scopedPan = panById(pans, selectedPan);
  const scopeName = scopedPan ? maskPanText(scopedPan.label) : "this PAN";
  const packComplete = gains ? gains.tax_pack_complete ?? gains.totals_complete : true;
  const packMissingCount = gains
    ? gains.tax_pack_missing_count ?? gains.incomplete_rows?.length ?? 0
    : 0;
  const packStatusText = packComplete
    ? "Complete"
    : `Incomplete: ${packMissingCount} ${packMissingCount === 1 ? "thing" : "things"} missing`;

  const unknownFigures = new Set(gains?.unknown_figures ?? []);
  const figureUnknown = (key: string) => unknownFigures.has(key);
  const limitNum = Number(gains?.ltcg_112a_exemption_limit || 0);
  const usedNum = Number(gains?.ltcg_112a_exemption_used || 0);
  const pctUsed = limitNum > 0 ? Math.min(100, (usedNum / limitNum) * 100) : 0;
  // Headroom is the exemption plus losses that new 112A gains would set off first, so it can
  // exceed the exemption itself (e.g. ₹1.75 L after a ₹50,000 net 112A loss).
  const limitLabel = `₹${formatIndianNumber(limitNum, { compact: true })}`;
  const gainsHeadroomNum = Number(gains?.ltcg_112a_headroom || 0);
  // The asset filter only limits which rows are listed. Totals, tax and headroom are PAN-wide,
  // because the 112A exemption and loss set-off apply across all of a PAN's assets.
  const rowsFiltered =
    tab === "harvest"
      ? !!harvest && harvest.rows_filter !== "all"
      : !!gains && gains.rows_filter !== "all";
  const barColor =
    pctUsed >= 100
      ? "var(--cv-loss)"
      : pctUsed >= 80
      ? "var(--cv-warning)"
      : "var(--cv-brand)";

  const handleDownloadPack = async (event: React.MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    setDownloadError(null);
    const href = `/api/tax-pack.zip?fy=${encodeURIComponent(selectedFy)}&pan_id=${encodeURIComponent(selectedPan)}`;
    try {
      const response = await fetch(href, { credentials: "same-origin" });
      if (!response.ok) {
        let message = `Could not download the tax pack (HTTP ${response.status}).`;
        try {
          const body = await response.json();
          if (typeof body?.detail === "string" && body.detail.trim()) {
            message = `Could not download the tax pack: ${body.detail}`;
          }
        } catch {
          // keep the status message for non-JSON errors
        }
        throw new Error(message);
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = /filename="([^"]+)"/.exec(disposition);
      const filename = match?.[1] || `chavanni-tax-pack-${selectedFy}.zip`;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (error) {
      const message =
        error instanceof Error && error.message
          ? error.message
          : "Could not download the tax pack.";
      if (onError) onError(message);
      else setDownloadError(message);
    }
  };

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
          <h1 className="text-2xl font-semibold">
            {tab === "income" ? "Dividends & Interest Income" : "Tax & Schedule 112A"}
          </h1>
          <Badge>
            {scopedPan ? (
              <>
                <span className="font-medium">{maskPanText(scopedPan.label)}</span>
                <span className="text-ink-muted">PAN</span>
                <PanText pan={scopedPan.pan} privacy={privacy} />
              </>
            ) : (
              <span className="font-mono">Family Scope</span>
            )}
          </Badge>
          <Select
            aria-label="Financial Year"
            value={selectedFy}
            onChange={(e) => onSelectFy(e.target.value)}
            fieldSize="md"
          >
            {availableFys.map((fy) => (
              <option key={fy} value={fy}>
                FY {fy} (Apr–Mar)
              </option>
            ))}
          </Select>
        </div>

        <div className="flex flex-wrap items-start gap-2">
          {selectedPan && (
            <div className="flex flex-col items-start gap-0.5">
              <ButtonLink
                href={`/api/tax-pack.zip?fy=${encodeURIComponent(selectedFy)}&pan_id=${encodeURIComponent(selectedPan)}`}
                onClick={handleDownloadPack}
                aria-describedby="tax-pack-status"
                variant="primary"
                size="md"
              >
                <DownloadIcon className="w-3.5 h-3.5" />
                <span>Download tax pack</span>
              </ButtonLink>
              <span
                id="tax-pack-status"
                data-testid="tax-pack-status"
                className={`text-2xs leading-tight ${
                  gains
                    ? packComplete
                      ? "text-gain"
                      : "text-warning"
                    : "text-ink-muted"
                }`}
              >
                {gains ? packStatusText : ""}
              </span>
            </div>
          )}
          {tab === "income" ? (
            <ButtonLink
              href={`/api/income.csv?fy=${encodeURIComponent(selectedFy)}${
                selectedPan ? `&pan_id=${encodeURIComponent(selectedPan)}` : ""
              }`}
              download={`chavanni_${sampleMode ? "sample_" : ""}income_${selectedFy}.csv`}
              variant="primary"
              size="md"
            >
              <DownloadIcon className="w-3.5 h-3.5" />
              <span>Export Income CSV</span>
            </ButtonLink>
          ) : (
            selectedPan && (
              <ButtonLink
                href={`/api/gains/schedule-112a.csv?fy=${encodeURIComponent(selectedFy)}&pan_id=${encodeURIComponent(selectedPan)}`}
                download={`chavanni_${sampleMode ? "sample_" : ""}schedule_112a_${selectedFy}.csv`}
                variant="secondary"
                size="md"
              >
                <DownloadIcon className="w-3.5 h-3.5" />
                <span>Export Schedule 112A CSV</span>
              </ButtonLink>
            )
          )}
        </div>
      </div>

      {downloadError && (
        <div
          role="alert"
          className="p-3 rounded-md border border-error bg-error-soft text-error text-sm"
        >
          {downloadError}
        </div>
      )}

      {taxLabels && taxLabels.status === "not_verified" && (
        <div
          role="status"
          className="p-3 rounded-md border border-warning/50 bg-warning-soft text-sm leading-relaxed"
        >
          <strong>Tax rate labels for FY {selectedFy || "unknown"} are not verified.</strong>{" "}
          {taxLabels.stcg_111a_note}
        </div>
      )}

      {/* Unified 3-Tab Strip */}
      <SegmentedControl
        ariaLabel="Tax view"
        size="md"
        value={tab}
        onChange={setTab}
        options={[
          {
            value: "realized",
            label: selectedPan
              ? `Realized gains (${gains?.rows.length || 0})`
              : "Realized gains & 112A",
          },
          { value: "harvest", label: "Tax harvesting" },
          { value: "income", label: `Dividends & Interest (${income?.events.length || 0})` },
        ]}
      />

      {selectedPan && tab !== "income" && gains && gains.tax_quality.state !== "exact" && (
        <div
          role="status"
          className="p-3 rounded-md border border-warning/50 bg-warning-soft text-sm leading-relaxed text-ink"
        >
          {qualityBrief(gains.tax_quality, privacy)}{" "}
          {gains.tax_quality.state === "estimated"
            ? "Estimated from unverified inputs."
            : "Left out of this estimate until fixed."}
        </div>
      )}

      {/* Exemption Summary Strip (when single PAN & gains/harvest tabs) */}
      {selectedPan && tab !== "income" && gains && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 items-stretch">
          <div className="cv-card p-4 space-y-1.5 min-w-0">
            <div className="text-2xs font-medium text-ink-muted flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.ltcg_112a_label ?? "Equity LTCG"}</span>
              <InfoTip term="SEC_112A" explanation={taxLabels?.ltcg_112a_note} />
            </div>
            <div className="text-xl font-medium flex flex-wrap items-center gap-1.5">
              <Money
                value={figureUnknown("ltcg_112a_gain") ? null : gains.ltcg_112a_gain}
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
            <Meter
              percent={
                figureUnknown("ltcg_112a_gain") || figureUnknown("ltcg_112a_exemption_used")
                  ? 0
                  : pctUsed
              }
              color={barColor}
            />
            {figureUnknown("ltcg_112a_headroom") ? (
              <div className="text-2xs text-ink-muted flex flex-wrap items-center gap-1">
                <span>
                  Tax-free room left: <Money value={null} privacy={privacy} />
                </span>
                <span className="ml-2">
                  Exemption left:{" "}
                  <Money
                    value={
                      figureUnknown("ltcg_112a_exemption_left")
                        ? null
                        : gains.ltcg_112a_exemption_left
                    }
                    privacy={privacy}
                  />
                </span>
                <QualityBadge
                  quality={gains.tax_quality}
                  subject="Tax-free 112A room"
                  compact
                />
              </div>
            ) : (
              <>
                <div className="text-2xs text-ink-muted flex flex-wrap items-center gap-1">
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
                <div className="text-2xs text-ink-muted">
                  {gainsHeadroomNum > limitNum
                    ? `${limitLabel} exemption plus losses that new gains offset first`
                    : gainsHeadroomNum <= 0
                    ? "New 112A gains would add to the estimated tax"
                    : `Yearly exemption: ${limitLabel}`}
                </div>
                <div className="text-2xs text-ink-muted">
                  Exemption left:{" "}
                  <Money
                    value={
                      gains.ltcg_112a_exemption_left ??
                      Number(gains.ltcg_112a_exemption_limit) -
                        Number(gains.ltcg_112a_exemption_used)
                    }
                    privacy={privacy}
                  />
                </div>
              </>
            )}
            <ExemptionOrderStatus
              gains={gains}
              place="exemption"
              label="Exemption set against 10% gains first"
            />
          </div>

          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-2xs font-medium text-ink-muted flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.stcg_111a_label ?? "Equity STCG"}</span>
              <InfoTip term="SEC_111A" explanation={taxLabels?.stcg_111a_note} />
            </div>
            <div className="text-xl font-medium flex flex-wrap items-center gap-1.5">
              <Money
                value={figureUnknown("stcg_111a_gain") ? null : gains.stcg_111a_gain}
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
            <div className="text-2xs text-ink-muted">
              Est. tax:{" "}
              <Money
                value={figureUnknown("estimated_stcg_111a_tax") ? null : gains.estimated_stcg_111a_tax}
                privacy={privacy}
              />
            </div>
          </div>

          <div className="cv-card p-4 space-y-1 min-w-0">
            <div className="text-2xs font-medium text-ink-muted flex items-center gap-1 flex-wrap min-w-0">
              <span>{taxLabels?.debt_50aa_label ?? "Debt / specified funds (Slab)"}</span>
              <InfoTip term="SEC_50AA" explanation={taxLabels?.debt_50aa_note} />
            </div>
            <div className="text-xl font-medium flex flex-wrap items-center gap-1.5">
              <Money
                value={figureUnknown("stcg_slab_gain") ? null : gains.stcg_slab_gain}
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
            <div className="text-2xs text-ink-muted">
              {taxLabels?.ltcg_112_label ?? "Other LTCG"}:{" "}
              <Money value={figureUnknown("ltcg_112_gain") ? null : gains.ltcg_112_gain} privacy={privacy} />
            </div>
          </div>

          <div data-testid="estimated-tax-card" className="cv-card p-4 space-y-1 min-w-0 flex flex-col">
            <div className="text-2xs font-medium text-ink-muted flex items-center gap-1 flex-wrap">
              <span>Est. CG Tax (all capital gains)</span>
              {(gains.estimate_leaves_out ?? []).length > 0 && (
                <InfoTip
                  label={`What this estimate leaves out (${(gains.estimate_leaves_out ?? []).length})`}
                  explanation={(gains.estimate_leaves_out ?? []).map((item) => `• ${item}`).join("\n")}
                />
              )}
            </div>
            <div className="text-xl font-medium flex flex-wrap items-center gap-1.5">
              <Money
                value={
                  figureUnknown("estimated_total_tax")
                    ? null
                    : Number(
                        gains.estimated_total_tax ??
                          Number(gains.estimated_ltcg_112a_tax) +
                            Number(gains.estimated_stcg_111a_tax) +
                            Number(gains.estimated_ltcg_112_tax)
                      )
                }
                privacy={privacy}
              />
              <QualityBadge
                quality={gains.tax_quality}
                subject="Estimated capital gains tax"
                compact
              />
            </div>
            <div className="text-2xs text-ink-muted">
              Taxable 112A:{" "}
              <Money value={figureUnknown("ltcg_112a_taxable") ? null : gains.ltcg_112a_taxable} privacy={privacy} />
            </div>
            <ExemptionOrderStatus
              gains={gains}
              place="estimated-tax"
              label="Estimated tax uses the exemption on 10% gains first"
            />
            <div className="text-2xs text-ink-muted flex flex-wrap items-center gap-1.5">
              <span>Losses set off lowest-taxed first</span>
              <Badge tone="warning">
                Not verified
              </Badge>
              <InfoTip label="Loss set-off order" explanation={gains.loss_set_off_note} />
            </div>
          </div>
        </div>
      )}

      {selectedPan && tab !== "income" && rowsFiltered && (
        <p className="max-w-prose text-xs text-ink-muted">
          Filters only change the rows below; totals cover all this PAN&apos;s assets.
        </p>
      )}

      {tab === "income" && (
        <TaxIncomeView
          income={income}
          privacy={privacy}
          themeKey={themeKey}
          expandedIncomeKey={expandedIncomeKey}
          setExpandedIncomeKey={setExpandedIncomeKey}
        />
      )}

      {tab !== "income" && !selectedPan && pans.length === 0 && (
        <div className="cv-card p-6 max-w-2xl space-y-3">
          <h2 className="text-xl font-semibold text-ink">
            No family members yet
          </h2>
          <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
            This page shows realized gains, tax harvesting options and the Schedule 112A export for
            one person at a time. Import a statement to add your first PAN, or add a PAN in
            Settings → Family &amp; PANs; then the gains, tax estimate and disposals for the
            financial year will appear here.
          </p>
          <div className="flex flex-wrap gap-2 pt-1">
            <ButtonLink
              href="#inbox"
              variant="primary"
              size="md"
            >
              Import statements
            </ButtonLink>
            <ButtonLink
              href="#settings?tab=family"
              variant="secondary"
              size="md"
            >
              Add a PAN in Settings
            </ButtonLink>
          </div>
        </div>
      )}

      {tab !== "income" && !selectedPan && pans.length > 0 && (
        <TaxPanPicker
          pans={pans}
          selectedFy={selectedFy}
          taxLabels={taxLabels}
          onSelectPan={onSelectPan}
        />
      )}

      {tab === "realized" && selectedPan && gains && (
        <TaxRealizedTab
          gains={gains}
          privacy={privacy}
          selectedFy={selectedFy}
          scopeName={scopeName}
          expandedSaleKey={expandedSaleKey}
          rowsFiltered={rowsFiltered}
          expandedSpecKey={expandedSpecKey}
          setExpandedSpecKey={setExpandedSpecKey}
          costEntryKey={costEntryKey}
          setCostEntryKey={setCostEntryKey}
          costEntryBusy={costEntryBusy}
          setCostEntryBusy={setCostEntryBusy}
          onEditEvent={onEditEvent}
          onOpenTaxClass={onOpenTaxClass}
        />
      )}

      {tab === "harvest" && selectedPan && harvest && (
        <TaxHarvestTab
          harvest={harvest}
          privacy={privacy}
          selectedFy={selectedFy}
        />
      )}

      <footer className="text-xs text-ink-muted pt-3 border-t border-rule">
        {taxLabels?.rules_disclaimer ||
          gains?.rules_disclaimer ||
          income?.rules_disclaimer ||
          harvest?.rules_disclaimer ||
          "Estimate, not tax advice."}
      </footer>
    </div>
    </SaleExpandContext.Provider>
  );
};
