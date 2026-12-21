import React from "react";
import type { components } from "../../api/schema";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { accountNameWithOwner } from "../../lib/pan";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { ScrollArea } from "../ui/ScrollArea";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

export const HoldingDetailLots: React.FC<{
  detail: HoldingDetailResponse;
  privacy: boolean;
  onEnterCost: (eventId: number | null) => void;
}> = ({ detail, privacy, onEnterCost }) => {
  const schemeChangeEventIds = new Set(
    detail.events.filter((e) => e.nps_scheme_change).map((e) => String(e.id))
  );
  return (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <h4 className="font-medium text-sm">Open FIFO lots ({detail.lots.length})</h4>
            </div>

            <ScrollArea label="Open lots of this holding">
              <table className="cv-ledger-table cv-ledger-table-compact">
                <thead>
                  <tr>
                    <th>Acq</th>
                    <th>Account</th>
                    <th className="num">Units</th>
                    <th className="num">Cost</th>
                    <th>Term</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.lots.map((l) => (
                    <tr key={`${l.account_id}-${l.lot_id}`}>
                      <td className="font-mono text-2xs">
                        {l.acq_date ?? (
                          <span title={l.recorded_on ? `Recorded on ${l.recorded_on}` : undefined}>
                            <span className="font-sans text-ink-muted">Unknown</span>
                            {l.recorded_on && (
                              <span className="block text-2xs text-ink-muted">held by {l.recorded_on}</span>
                            )}
                          </span>
                        )}
                      </td>
                      <td className="text-2xs">
                        {accountNameWithOwner(l.account_label, l.owner_pan)}
                      </td>
                      <td className="num">
                        {Number.isFinite(Number(l.remaining_units))
                          ? Number(l.remaining_units).toFixed(3)
                          : l.remaining_units}
                      </td>
                      <td className="num">
                        {l.remaining_cost === null ? (
                          <span className="text-ink-muted">—</span>
                        ) : (
                          <>
                            <Money value={l.remaining_cost} privacy={privacy} decimals={2} />
                            {Number(l.bonus_stripping_adjustment ?? "0") > 0 && (
                              <span className="block text-2xs text-ink-muted">
                                paid <Money value={l.paid_remaining_cost} privacy={privacy} decimals={2} />
                                {" + "}adj.{" "}
                                <Money value={l.bonus_stripping_adjustment} privacy={privacy} decimals={2} />
                              </span>
                            )}
                          </>
                        )}
                        {l.event_id !== null &&
                          !schemeChangeEventIds.has(String(l.event_id)) &&
                          !l.cost_unknown_from_charge &&
                          (!l.cost_known || !l.acquired_known) && (
                          <Button
                            onClick={() => {
                              onEnterCost(l.event_id ?? null);
                            }}
                            variant="link"
                            size="xs"
                            className="ml-auto mt-0.5"
                          >
                            Enter cost &amp; date
                          </Button>
                        )}
                      </td>
                      <td>
                        <div className="flex flex-wrap items-center gap-1">
                          {l.term_status ? (
                            <Badge
                              tone={l.term_status === "LTCG"
                                  ? "positive"
                                  : "neutral"}
                            >
                              {l.term_status}
                            </Badge>
                          ) : (
                            <span
                              className="text-2xs text-ink-muted"
                              title={l.rule_note ? "Needs a price and a known cost" : "Needs the purchase date"}
                            >
                              Unknown
                            </span>
                          )}
                          <QualityBadge
                            quality={l.quality}
                            subject={`${l.instrument_name} lot`}
                            compact
                          />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollArea>
          </div>
  );
};
