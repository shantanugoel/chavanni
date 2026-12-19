import { ChevronDown, ChevronRight } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { qualityExplanation } from "../../lib/quality";
import { costSourceLabel, evidencePillClass, evidenceLabel, lowerOrUpper } from "../../lib/tax";

type TaxRuleDto = components["schemas"]["TaxRuleDto"];
type QualityDto = components["schemas"]["QualityDto"];

export const SaleExpandContext = React.createContext<{
  expandedKey: string | null;
  toggle: (key: string) => void;
}>({ expandedKey: null, toggle: () => {} });

export const SaleExpandButton: React.FC<{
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

export const RuleDetails: React.FC<{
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
