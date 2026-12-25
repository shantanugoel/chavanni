import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { hidesEventUnitsAndPrice, showsEventAmount } from "../../lib/holdingsPanel";
import type { OverviewNavigate } from "../../lib/overview";
import { eventTypeLabel } from "../../lib/labels";
import { EventMark } from "../common/EventMark";
import { isEverydayEvent } from "../common/marks/kinds";
import { InstrumentName, TwoLineRow } from "../common/TwoLineRow";
import { Button, Card } from "../ui";
import { formatDayMonth } from "../../lib/istDate";
import { formatUnits } from "../../lib/units";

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
            <Card className="text-sm">
              <ul className="divide-y divide-rule">
                {data.recent_events.map((ev) => (
                  <li
                    key={ev.id}
                    onClick={() => onNavigate("holdings", { instrumentId: ev.instrument_id })}
                    className="mk-play cursor-pointer px-3 py-2.5 hover:bg-surface-sunken/60"
                  >
                    <TwoLineRow
                      mark={<EventMark eventType={ev.event_type} />}
                      title={
                        <button
                          type="button"
                          onClick={(e) => {
                            // The row around it opens the holding too.
                            e.stopPropagation();
                            onNavigate("holdings", { instrumentId: ev.instrument_id });
                          }}
                          className="cursor-pointer rounded-item text-left"
                        >
                          <InstrumentName name={ev.instrument_name} />
                        </button>
                      }
                      value={
                        showsEventAmount(ev) ? (
                          <Money value={ev.amount} privacy={privacy} currency={ev.currency} short />
                        ) : (
                          <span className="text-ink-muted">—</span>
                        )
                      }
                      note={
                        <>
                          {!isEverydayEvent(ev.event_type) && `${eventTypeLabel(ev.event_type)} · `}
                          {formatDayMonth(ev.trade_date)}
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
                                  currency={ev.currency}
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
                  </li>
                ))}
              </ul>
            </Card>
          </section>
  );
