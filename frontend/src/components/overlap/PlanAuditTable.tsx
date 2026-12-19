import { AlertTriangle, CheckCircle2 } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];

/** Regular vs Direct Plan Audit. */
export const PlanAuditTable: React.FC<{ data: LookThroughResponse; privacy: boolean }> = ({ data, privacy }) => {
  const feeDragNum = Number(data.estimated_annual_commission_drag || 0);

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-[15px] font-semibold">Direct vs Regular Plan Audit</h2>
        {feeDragNum > 0 && (
          <span className="text-[12px] text-[var(--cv-warning)] font-semibold">
            Estimated 10-yr compounded drag: ~
            <Money value={Math.round(feeDragNum * 14)} privacy={privacy} />
          </span>
        )}
      </div>
      <div className="cv-card overflow-x-auto" tabIndex={0}>
        <table className="cv-ledger-table">
          <thead>
            <tr>
              <th>Plan</th>
              <th>Mutual Fund Scheme</th>
              <th className="num">Market Value</th>
              <th className="num">TER %</th>
              <th className="num">Est. Annual Drag</th>
            </tr>
          </thead>
          <tbody>
            {data.plan_audit.map((p) => (
              <tr key={p.instrument_id}>
                <td>
                  {p.plan_type === "regular" ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[4px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[11px] font-semibold">
                      <AlertTriangle className="w-3 h-3" />
                      Regular
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[4px] border border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[11px] font-semibold">
                      <CheckCircle2 className="w-3 h-3" />
                      Direct
                    </span>
                  )}
                </td>
                <td className="font-semibold">{p.scheme_name}</td>
                <td className="num">
                  <Money value={p.market_value} privacy={privacy} />
                </td>
                <td className="num">{p.ter ? `${p.ter}%` : "—"}</td>
                <td className="num">
                  {p.estimated_annual_drag ? (
                    <span className="text-[var(--cv-warning)] font-semibold">
                      <Money value={p.estimated_annual_drag} privacy={privacy} />
                    </span>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
};
