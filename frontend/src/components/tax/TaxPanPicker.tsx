import React from "react";
import type { components } from "../../api/schema";
import { InfoTip } from "../common/InfoTip";
import { maskPan, maskPanText } from "../../lib/pan";
import { Badge } from "../ui/Badge";
import { ArrowRightIcon, UsersIcon } from "../ui/icons";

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
        <div className="w-9 h-9 rounded-sm bg-accent-soft text-accent flex items-center justify-center shrink-0">
          <UsersIcon className="w-4 h-4" />
        </div>
        <div className="space-y-1">
          <h2 className="text-lg font-medium flex items-center gap-1.5">
            <span>Select a Family Member (PAN)</span>
            <InfoTip term="SEC_112A" explanation={taxLabels?.ltcg_112a_note} />
          </h2>
          <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
            Exemptions (including the {taxLabels?.ltcg_112a_exemption_label ?? "LTCG"} allowance)
            apply per PAN. Choose a person for FY {selectedFy || "this year"}.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
        {pans.map((p) => (
          <button
            key={p.pan_id}
            type="button"
            onClick={() => onSelectPan(p.pan_id)}
            className="p-3.5 rounded-md border border-rule-strong bg-surface hover:border-accent hover:bg-accent-soft/30 text-left transition-colors group"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-base text-ink">
                {maskPanText(p.label)}
              </span>
              {p.is_primary && (
                <Badge tone="accent">
                  Primary
                </Badge>
              )}
            </div>
            <div
              className="font-mono text-xs text-ink-muted mt-1"
              role="img"
              aria-label="PAN hidden"
            >
              {maskPan(p.pan)}
            </div>
            <div className="mt-2.5 text-xs font-medium text-accent inline-flex items-center gap-1">
              <span>View FY {selectedFy} tax worksheet</span>
              <ArrowRightIcon className="w-3 h-3 group-hover:translate-x-0.5 transition-transform" />
            </div>
          </button>
        ))}
      </div>
    </div>
  );
