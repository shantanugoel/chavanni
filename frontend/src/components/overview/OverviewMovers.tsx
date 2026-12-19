import { ShieldCheck, TrendingDown, TrendingUp } from "lucide-react";
import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import type { OverviewNavigate } from "../../lib/overview";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewMovers: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => {
  const topGainers = useMemo(() => data.top_gainers || [], [data.top_gainers]);
  const topLosers = useMemo(() => data.top_losers || [], [data.top_losers]);
  return (
    <>
          {(topGainers.length > 0 || topLosers.length > 0) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="cv-card p-4 space-y-2.5">
                <div className="flex items-center justify-between">
                  <h3 className="text-[13px] font-semibold flex items-center gap-1.5">
                    <TrendingUp className="w-4 h-4 text-[var(--cv-gain)]" />
                    <span>Top Gainers</span>
                  </h3>
                  <button
                    type="button"
                    onClick={() => onNavigate("holdings")}
                    className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    All holdings →
                  </button>
                </div>
                {topGainers.length === 0 ? (
                  <p className="text-[12px] text-[var(--cv-ink-muted)] py-2">
                    No priced holdings with gains yet.
                  </p>
                ) : (
                  <div className="divide-y divide-[var(--cv-rule)]">
                    {topGainers.map((h) => (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)] rounded-[5px] px-1.5 -mx-1.5 transition-colors"
                      >
                        <div className="min-w-0">
                          <div className="text-[12.5px] font-semibold truncate">{h.name}</div>
                          <div className="text-[11px] text-[var(--cv-ink-muted)]">
                            <Money value={h.market_value} privacy={privacy} /> · {h.weight_pct}%
                          </div>
                        </div>
                        <div className="text-right shrink-0 text-[12px] font-semibold">
                          <Money
                            value={h.unrealized_gain}
                            privacy={privacy}
                            signed
                            showArrow
                            pct={h.unrealized_gain_pct}
                          />
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {topLosers.length > 0 ? (
                <div className="cv-card p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <h3 className="text-[13px] font-semibold flex items-center gap-1.5">
                      <TrendingDown className="w-4 h-4 text-[var(--cv-loss)]" />
                      <span>Losers / Laggards</span>
                    </h3>
                    <button
                      type="button"
                      onClick={() => onNavigate("tax")}
                      className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                    >
                      Tax harvesting →
                    </button>
                  </div>
                  <div className="divide-y divide-[var(--cv-rule)]">
                    {topLosers.map((h) => (
                      <button
                        key={h.instrument_id}
                        type="button"
                        onClick={() => onNavigate("holdings", { instrumentId: h.instrument_id })}
                        className="w-full py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)] rounded-[5px] px-1.5 -mx-1.5 transition-colors"
                      >
                        <div className="min-w-0">
                          <div className="text-[12.5px] font-semibold truncate">{h.name}</div>
                          <div className="text-[11px] text-[var(--cv-ink-muted)]">
                            <Money value={h.market_value} privacy={privacy} /> · {h.weight_pct}%
                          </div>
                        </div>
                        <div className="text-right shrink-0 text-[12px] font-semibold">
                          <Money
                            value={h.unrealized_gain}
                            privacy={privacy}
                            signed
                            showArrow
                            pct={h.unrealized_gain_pct}
                          />
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="cv-card p-4 flex flex-col justify-between space-y-3 bg-[var(--cv-gain-soft)]/35">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--cv-gain)]">
                      <ShieldCheck className="w-4 h-4" />
                      <span>Portfolio Health · All holdings in profit</span>
                    </div>
                    <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
                      {data.cost_unknown_count > 0 || data.unpriced_count > 0
                        ? `Every priced position with a known cost in ${data.scope_label} currently trades above its FIFO cost basis. Holdings with unknown cost or no price are not included.`
                        : `Every priced position in ${data.scope_label} currently trades above its FIFO cost basis.`}{" "}
                      Check LTCG exemption harvesting headroom or inspect look-through overlap.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onNavigate("tax")}
                      className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                    >
                      Tax harvesting →
                    </button>
                    <button
                      type="button"
                      onClick={() => onNavigate("overlap")}
                      className="px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
                    >
                      Overlap &amp; risk →
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
    </>
  );
};
