import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { Badge } from "../ui/Badge";
import { AlertIcon, CheckCircleIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];

/** Regular vs Direct Plan Audit. */
export const PlanAuditTable: React.FC<{ data: LookThroughResponse; privacy: boolean }> = ({ data, privacy }) => {
  const feeDragNum = Number(data.estimated_annual_commission_drag || 0);

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-md font-medium">Direct vs Regular Plan Audit</h2>
        {feeDragNum > 0 && (
          <span className="text-xs text-warning font-medium">
            Estimated 10-yr compounded drag: ~
            <Money value={Math.round(feeDragNum * 14)} privacy={privacy} />
          </span>
        )}
      </div>
      <ScrollArea label="Plan audit" frame="card">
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
                    <Badge tone="warning">
                      <AlertIcon className="w-3 h-3" />
                      Regular
                    </Badge>
                  ) : (
                    <Badge tone="positive">
                      <CheckCircleIcon className="w-3 h-3" />
                      Direct
                    </Badge>
                  )}
                </td>
                <td className="font-medium">{p.scheme_name}</td>
                <td className="num">
                  <Money value={p.market_value} privacy={privacy} />
                </td>
                <td className="num">{p.ter ? `${p.ter}%` : "—"}</td>
                <td className="num">
                  {p.estimated_annual_drag ? (
                    <span className="text-warning font-medium">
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
      </ScrollArea>
    </section>
  );
};
