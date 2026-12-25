import React from "react";
import type { components } from "../../api/schema";
import { formatDayMonth } from "../../lib/istDate";
import { instrumentKindLabel } from "../../lib/labels";
import { isBalanceAsset } from "../../lib/manualAccounts";
import { formatUnits } from "../../lib/units";
import { QualityBadge } from "../common/QualityBadge";
import { InstrumentName } from "../common/TwoLineRow";
import { Money } from "../money/Money";
import { Badge } from "../ui";
import { Building2, Coins, Landmark, Layers, Lock, PieChart, PiggyBank, Puzzle } from "../ui/icons";

type HoldingDto = components["schemas"]["HoldingDto"];

const FUND = { tint: "bg-chart-1/12 text-chart-1", shape: <PieChart /> };
const SHARE = { tint: "bg-chart-5/15 text-chart-5", shape: <Building2 /> };
const ETF = { tint: "bg-chart-6/15 text-chart-6", shape: <Layers /> };
const GOLD = { tint: "bg-highlight-soft text-highlight", shape: <Coins /> };
const PENSION = { tint: "bg-chart-3/15 text-chart-3", shape: <PiggyBank /> };
const DEPOSIT = { tint: "bg-surface-sunken text-ink-muted", shape: <Landmark /> };
const OTHER = { tint: "bg-surface-sunken text-ink-muted", shape: <Puzzle /> };

const MARKS: Record<string, typeof FUND> = {
  mutual_fund: FUND,
  equity: SHARE,
  etf: ETF,
  sgb: GOLD,
  epf: PENSION,
  ppf: PENSION,
  nps: PENSION,
  fixed_deposit: DEPOSIT,
};

/** What kind of thing a holding is, as a shape for scanning the list. */
export const HoldingMark: React.FC<{ holding: HoldingDto }> = ({ holding: h }) => {
  const gold = /\bgold\b/i.test(h.sub_category ?? "");
  const { tint, shape } = gold ? GOLD : MARKS[h.kind] ?? OTHER;
  return (
    <span
      aria-hidden
      className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full [&_svg]:size-4 ${tint}`}
    >
      {shape}
    </span>
  );
};

/** The name, and "Locked" when the money can't be taken out yet. */
export const HoldingTitle: React.FC<{
  holding: HoldingDto;
  /** Makes the name a button that opens the holding, for a list whose rows can't take focus. */
  onOpen?: () => void;
}> = ({ holding: h, onOpen }) => {
  const locked = h.nps_details?.locked;
  const name = (
    <>
      <span className="font-semibold">
        <InstrumentName name={h.name} />
      </span>{" "}
      {locked && (
        <span className="ml-0.5 inline-flex items-center gap-1 align-[-0.1em] text-xs font-normal whitespace-nowrap text-ink-muted [&_svg]:size-3.5">
          <Lock aria-hidden />
          <span>Locked</span>
        </span>
      )}
    </>
  );
  if (!onOpen) return name;
  return (
    <button
      type="button"
      aria-label={`View details for ${h.name}${locked ? ", locked" : ""}`}
      onClick={(e) => {
        // The row around it opens the holding too.
        e.stopPropagation();
        onOpen();
      }}
      className="cursor-pointer rounded-item text-left"
    >
      {name}
    </button>
  );
};

/** How the value is made up: "1,200 × ₹1,785". Wide lists add kind and share. */
export const HoldingNote: React.FC<{
  holding: HoldingDto;
  privacy: boolean;
  /** Share of everything shown, in percent. */
  weight: number | null;
  /** The newest price date in the list. A row says its own date only when it is older. */
  pricesAsOf: string | null;
}> = ({ holding: h, privacy, weight, pricesAsOf }) => {
  const kind = h.sub_category || instrumentKindLabel(h.kind);
  const balance = isBalanceAsset(h.kind);
  const price = h.latest_price;
  return (
    <>
      {balance ? (
        <span>
          {kind}
          {!privacy && h.fd_reference_masked ? ` · ${h.fd_reference_masked}` : ""}
        </span>
      ) : (
        <>
          <span className="hidden md:inline">{kind} · </span>
          <span className="whitespace-nowrap">
            {formatUnits(h.units)}
            {price !== null ? (
              <>
                {" × "}
                <Money
                  value={price}
                  privacy={privacy}
                  decimals={Number.isInteger(Number(price)) ? 0 : 2}
                />
              </>
            ) : (
              " units, no price yet"
            )}
          </span>
        </>
      )}
      {weight !== null && <span className="hidden md:inline"> · {weight.toFixed(1)}% of total</span>}
      {!balance && h.price_date && pricesAsOf && h.price_date < pricesAsOf && (
        <span> · price from {formatDayMonth(h.price_date)}</span>
      )}
    </>
  );
};

/** What a person should know before trusting a holding's figures. Most holdings have none. */
export const HoldingFlags: React.FC<{ holding: HoldingDto; children?: React.ReactNode }> = ({
  holding: h,
  children,
}) => (
  <div className="flex flex-wrap items-center gap-x-1.5 empty:hidden">
    {h.plan_type === "regular" && (
      <Badge tone="warning" className="mt-1 shrink-0">
        Regular
      </Badge>
    )}
    <QualityBadge quality={h.quality} subject={h.name} compact />
    {children}
  </div>
);

/** The gain so far, or a dash that says what is missing. */
export const HoldingGain: React.FC<{ holding: HoldingDto; privacy: boolean }> = ({ holding: h, privacy }) =>
  h.cost_basis === null || h.market_value === null ? (
    <span
      className="text-ink-muted"
      title={h.market_value === null ? "Needs a price: not guessed" : "Needs the cost: not guessed"}
    >
      —
    </span>
  ) : (
    <Money value={h.unrealized_gain} privacy={privacy} signed pct={h.unrealized_gain_pct} />
  );

/** What it is worth, with the gain under it. */
export const HoldingValue: React.FC<{ holding: HoldingDto; privacy: boolean }> = ({ holding: h, privacy }) => (
  <div className="text-right tabular-nums">
    <div className="font-semibold text-ink">
      <Money value={h.market_value} privacy={privacy} />
    </div>
    <div className="mt-0.5 text-xs">
      <HoldingGain holding={h} privacy={privacy} />
    </div>
  </div>
);

/** The yearly return. The column says it is yearly, so only a holding under a year old adds a note. */
export const HoldingReturn: React.FC<{ holding: HoldingDto }> = ({ holding: h }) => {
  if (h.xirr_pct === null || h.xirr_pct === "") {
    return h.xirr_note ? (
      <span className="text-ink-muted" title={h.xirr_note} aria-label={`XIRR left out. ${h.xirr_note}`}>
        Left out
      </span>
    ) : (
      <span className="text-ink-muted">—</span>
    );
  }
  const n = Number(h.xirr_pct);
  return (
    <div className="tabular-nums">
      <div className={n > 0 ? "text-gain" : n < 0 ? "text-loss" : "text-ink-muted"}>
        {n > 0 ? "+" : n < 0 ? "−" : ""}
        {Math.abs(n).toFixed(1)}%
      </div>
      {!h.xirr_annualised && n !== 0 && <div className="mt-0.5 text-xs text-ink-muted">so far</div>}
    </div>
  );
};
