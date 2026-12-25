import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { hidesEventUnitsAndPrice, showsEventAmount } from "../../lib/holdingsPanel";
import type { OverviewNavigate } from "../../lib/overview";
import { EventMark } from "../common/EventMark";
import { InstrumentName, TwoLineRow } from "../common/TwoLineRow";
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
                    <th>Instrument</th>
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
                      <td colSpan={2}>
                        <TwoLineRow
                          mark={<EventMark eventType={ev.event_type} />}
                          title={<InstrumentName name={ev.instrument_name} />}
                          value={
                            showsEventAmount(ev) ? (
                              <Money value={ev.amount} privacy={privacy} />
                            ) : (
                              <span className="text-ink-muted">—</span>
                            )
                          }
                          note={
                            <>
                              {eventTypeLabel(ev.event_type)} · {formatDayMonth(ev.trade_date)}
                              <span className="hidden md:inline"> · {ev.account_label}</span>
                              {ev.statement_note && ` · ${ev.statement_note}`}
                            </>
                          }
                          subvalue={
                            !hidesEventUnitsAndPrice(ev) && (
                              <>
                                {formatUnits(ev.quantity)}
                                {Number(ev.price) > 0 ? (
                                  <>
                                    {" × "}
                                    <Money
                                      value={ev.price}
                                      privacy={privacy}
                                      decimals={Number.isInteger(Number(ev.price)) ? 0 : 2}
                                    />
                                  </>
                                ) : (
                                  " units"
                                )}
                              </>
                            )
                          }
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </section>
  );
