import { ArrowRight, Users } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { InfoTip } from "../common/InfoTip";
import { maskPan, maskPanText } from "../../lib/pan";

type PanDto = components["schemas"]["PanDto"];
type TaxLabelsResponse = components["schemas"]["TaxLabelsResponse"];

export const TaxPanPicker: React.FC<{
  pans: PanDto[];
  selectedFy: string;
  taxLabels: TaxLabelsResponse | null;
  onSelectPan: (panId: string) => void;
}> = ({ pans, selectedFy, taxLabels, onSelectPan }) => (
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
