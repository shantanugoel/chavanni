import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { showsEventAmount } from "../../lib/holdingsPanel";
import { eventTypePillClass, type OverviewNavigate } from "../../lib/overview";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewRecentActivity: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => (
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-[15px] font-semibold tracking-tight">Recent activity</h2>
              <button
                type="button"
                onClick={() => onNavigate("holdings")}
                className="text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
              >
                Open full ledger →
              </button>
            </div>
            <div className="cv-card overflow-x-auto" tabIndex={0}>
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
                      <td className="font-mono-code text-[12px] whitespace-nowrap">
                        {ev.trade_date}
                      </td>
                      <td>
                        <span
                          className={`px-1.5 py-0.5 text-[10px] font-semibold rounded-[2px] border whitespace-nowrap ${eventTypePillClass(
                            ev.event_type
                          )}`}
                        >
                          {ev.event_type}
                        </span>
                      </td>
                      <td className="font-semibold max-w-[240px] truncate">{ev.instrument_name}</td>
                      <td className="text-[var(--cv-ink-muted)] text-[12px] whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num">
                        <span className="inline-flex flex-col items-end">
                          <span>{Number(ev.quantity).toFixed(3)}</span>
                          {ev.statement_note && (
                            <span className="text-[10px] text-[var(--cv-ink-muted)] text-right max-w-[180px] whitespace-normal leading-tight">
                              {ev.statement_note}
                            </span>
                          )}
                        </span>
                      </td>
                      <td className="num">
                        {showsEventAmount(ev) ? (
                          <Money value={ev.amount} currency={ev.currency} privacy={privacy} />
                        ) : (
                          <span className="text-[var(--cv-ink-muted)]">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
  );
