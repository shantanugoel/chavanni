import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { showsEventAmount } from "../../lib/holdingsPanel";
import { eventTypeTone, type OverviewNavigate } from "../../lib/overview";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { ScrollArea } from "../ui/ScrollArea";
import { CardHeader } from "../ui/CardHeader";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewRecentActivity: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => (
          <section className="space-y-2">
            <CardHeader
              as="h2"
              title="Recent activity"
              actions={
                <Button onClick={() => onNavigate("holdings")} variant="link">
                  Open full ledger →
                </Button>
              }
            />
            <ScrollArea label="Recent activity table" frame="card">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Type</th>
                    <th>Instrument</th>
                    <th>Account</th>
                    <th className="num">Units</th>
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
                      <td className="font-mono text-xs whitespace-nowrap">
                        {ev.trade_date}
                      </td>
                      <td>
                        <Badge
                          tone={eventTypeTone(ev.event_type)} className="whitespace-nowrap"
                        >
                          {ev.event_type}
                        </Badge>
                      </td>
                      <td className="max-w-[240px] truncate font-medium" title={ev.instrument_name}>
                        <button
                          type="button"
                          className="max-w-full truncate rounded-xs align-middle hover:underline"
                          onClick={(e) => {
                            e.stopPropagation();
                            onNavigate("holdings", { instrumentId: ev.instrument_id });
                          }}
                        >
                          {ev.instrument_name}
                        </button>
                      </td>
                      <td className="text-ink-muted text-xs whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num">
                        <span className="inline-flex flex-col items-end">
                          <span>{Number(ev.quantity).toFixed(3)}</span>
                          {ev.statement_note && (
                            <span className="text-xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-snug">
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
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollArea>
          </section>
  );
