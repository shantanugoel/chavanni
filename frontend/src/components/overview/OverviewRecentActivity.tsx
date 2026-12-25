import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { hidesEventUnitsAndPrice, showsEventAmount } from "../../lib/holdingsPanel";
import type { OverviewNavigate } from "../../lib/overview";
import { EventMark } from "../common/EventMark";
import { Button, Card } from "../ui";
import { formatDayMonth } from "../../lib/istDate";
import { formatUnits } from "../../lib/units";
import { eventTypeLabel } from "../../lib/labels";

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
                        <span className="inline-flex items-center gap-2 text-sm whitespace-nowrap">
                          <EventMark eventType={ev.event_type} size="sm" />
                          {eventTypeLabel(ev.event_type)}
                        </span>
                      </td>
                      <td className="font-semibold md:max-w-[240px] md:truncate">
                        <div className="flex items-center gap-3 md:contents">
                          <span className="md:hidden">
                            <EventMark eventType={ev.event_type} />
                          </span>
                          <div className="min-w-0 md:contents">
                            {ev.instrument_name}
                            <div className="mt-0.5 text-xs font-normal text-ink-muted md:hidden">
                              {eventTypeLabel(ev.event_type)} · {formatDayMonth(ev.trade_date)}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="hidden md:table-cell text-ink-muted text-sm whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num hidden md:table-cell">
                        <span className="inline-flex flex-col items-end">
                          <span>
                            {hidesEventUnitsAndPrice(ev) ? "—" : formatUnits(ev.quantity)}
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
                            {formatUnits(ev.quantity)}
                            {Number(ev.price) > 0 && (
                              <>
                                {" × "}
                                <Money
                                  value={ev.price}
                                  privacy={privacy}
                                  decimals={Number.isInteger(Number(ev.price)) ? 0 : 2}
                                />
                              </>
                            )}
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
