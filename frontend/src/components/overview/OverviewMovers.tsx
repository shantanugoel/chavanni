import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import type { OverviewNavigate } from "../../lib/overview";
import { Button } from "../ui/Button";
import { CardHeader } from "../ui/CardHeader";
import { ShieldCheckIcon, TrendingDownIcon, TrendingUpIcon } from "../ui/icons";

type OverviewResponse = components["schemas"]["OverviewResponse"];
type Mover = NonNullable<OverviewResponse["top_gainers"]>[number];

const MoverRows: React.FC<{
  holdings: Mover[];
  privacy: boolean;
  onSelect: (instrumentId: number) => void;
}> = ({ holdings, privacy, onSelect }) => (
  <div className="divide-y divide-rule">
    {holdings.map((h) => (
      <button
        key={h.instrument_id}
        type="button"
        onClick={() => onSelect(h.instrument_id)}
        className="-mx-2 flex w-[calc(100%+16px)] items-center justify-between gap-2 px-2 py-2.5 text-left transition-colors duration-fast hover:bg-hover active:bg-selected"
      >
        <div className="min-w-0">
          <div className="truncate text-sm font-medium" title={h.name}>
            {h.name}
          </div>
          <div className="text-xs text-ink-muted">
            <Money value={h.market_value} privacy={privacy} /> · {h.weight_pct}%
          </div>
        </div>
        <div className="shrink-0 text-right text-xs font-medium">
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
);

export const OverviewMovers: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => {
  const topGainers = data.top_gainers ?? [];
  const topLosers = data.top_losers ?? [];
  if (topGainers.length === 0 && topLosers.length === 0) return null;
  const openHolding = (instrumentId: number) => onNavigate("holdings", { instrumentId });

  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
      <div className="cv-card space-y-2 p-4">
        <CardHeader
          title={
            <>
              <TrendingUpIcon className="size-4 text-gain" />
              <span>Top Gainers</span>
            </>
          }
          actions={
            <Button variant="link" onClick={() => onNavigate("holdings")}>
              All holdings →
            </Button>
          }
        />
        {topGainers.length === 0 ? (
          <p className="max-w-prose py-2 text-xs text-ink-muted">No priced holdings with gains yet.</p>
        ) : (
          <MoverRows holdings={topGainers} privacy={privacy} onSelect={openHolding} />
        )}
      </div>

      {topLosers.length > 0 ? (
        <div className="cv-card space-y-2 p-4">
          <CardHeader
            title={
              <>
                <TrendingDownIcon className="size-4 text-loss" />
                <span>Losers / Laggards</span>
              </>
            }
            actions={
              <Button variant="link" onClick={() => onNavigate("tax")}>
                Tax harvesting →
              </Button>
            }
          />
          <MoverRows holdings={topLosers} privacy={privacy} onSelect={openHolding} />
        </div>
      ) : (
        <div className="cv-card flex flex-col justify-between gap-3 p-4">
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 text-base font-medium text-gain">
              <ShieldCheckIcon className="size-4" />
              <span>Portfolio Health · All holdings in profit</span>
            </div>
            <p className="max-w-prose text-sm leading-relaxed text-ink-muted">
              {data.cost_unknown_count > 0 || data.unpriced_count > 0
                ? `Every priced position with a known cost in ${data.scope_label} currently trades above its FIFO cost basis. Holdings with unknown cost or no price are not included.`
                : `Every priced position in ${data.scope_label} currently trades above its FIFO cost basis.`}{" "}
              Check LTCG exemption harvesting headroom or inspect look-through overlap.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => onNavigate("tax")}>Tax harvesting →</Button>
            <Button onClick={() => onNavigate("overlap")}>Overlap &amp; risk →</Button>
          </div>
        </div>
      )}
    </div>
  );
};
