import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { hidesEventUnitsAndPrice, showsEventAmount } from "../../lib/holdingsPanel";
import type { OverviewNavigate } from "../../lib/overview";
import { Badge, Button, Card, type Tone } from "../ui";
import { formatDayMonth } from "../../lib/istDate";
import { formatUnits } from "../../lib/units";
import { eventTypeLabel } from "../../lib/labels";

/** The same colours the ledger has always used for event types: buys gain, sells loss, income gold. */
function eventTypeTone(eventType: string): Tone {
  const t = eventType.toUpperCase();
  if (t === "BUY" || t === "SWITCH_IN" || t === "OPENING_LOT" || t === "SGB_ISSUE" || t === "RSU_VEST") return "gain";
  if (t === "SELL" || t === "SWITCH_OUT" || t === "REDEMPTION") return "loss";
  if (t === "DIVIDEND" || t === "DIVIDEND_REINVEST" || t === "INTEREST") return "highlight";
  return "neutral";
}

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewRecentActivity: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => (
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold tracking-tight">Recent activity</h2>
              <Button variant="link" size="sm" onClick={() => onNavigate("holdings")}>
                Open full ledger →
              </Button>
            </div>
            <Card className="overflow-x-auto" tabIndex={0}>
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    {/* Phones keep what happened and the amount; the rest sits under the name. */}
                    <th className="hidden md:table-cell">Date</th>
                    <th className="hidden md:table-cell">Type</th>
                    <th>Instrument</th>
                    <th className="hidden md:table-cell">Account</th>
                    <th className="num hidden md:table-cell">Units</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {data.recent_events.map((ev) => (
                    <tr
                      key={ev.id}
                      onClick={() => onNavigate("holdings", { instrumentId: ev.instrument_id })}
                      className="cursor-pointer"
                    >
                      <td className="hidden md:table-cell font-mono-figure text-sm whitespace-nowrap">
                        {formatDayMonth(ev.trade_date)}
                      </td>
                      <td className="hidden md:table-cell">
                        <Badge tone={eventTypeTone(ev.event_type)} mono caps>
                          {eventTypeLabel(ev.event_type)}
                        </Badge>
                      </td>
                      <td className="font-semibold md:max-w-[240px] md:truncate">
                        {ev.instrument_name}
                        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 font-normal md:hidden">
                          <Badge tone={eventTypeTone(ev.event_type)} mono caps>
                            {eventTypeLabel(ev.event_type)}
                          </Badge>
                          <span className="text-xs text-ink-muted">{formatDayMonth(ev.trade_date)}</span>
                        </div>
                      </td>
                      <td className="hidden md:table-cell text-ink-muted text-sm whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num hidden md:table-cell">
                        <span className="inline-flex flex-col items-end">
                          <span>
                            {hidesEventUnitsAndPrice(ev) ? "—" : formatUnits(ev.quantity, 3)}
                          </span>
                          {ev.statement_note && (
                            <span className="text-2xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-tight">
                              {ev.statement_note}
                            </span>
                          )}
                        </span>
                      </td>
                      <td className="num">
                        {showsEventAmount(ev) ? (
                          <Money value={ev.amount} privacy={privacy} />
                        ) : (
                          <span className="text-ink-muted">—</span>
                        )}
                        {!hidesEventUnitsAndPrice(ev) && (
                          <div className="text-xs text-ink-muted whitespace-nowrap md:hidden">
                            {formatUnits(ev.quantity, 3)} units
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </section>
  );
