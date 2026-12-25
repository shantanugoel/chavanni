import React from "react";
import type { components } from "../../api/schema";
import { groupDigits } from "../../lib/units";
import { Money, formatIndianNumber } from "../money/Money";
import { PanText } from "../common/PanText";

type HoldingImpactDto = components["schemas"]["ReviewAccountImpactDto"];

const num = (value: string | null | undefined) =>
  value === null || value === undefined ? null : Number(value);

/** The difference in whole paise, so no decimal is lost on the way. */
const rupeeDiff = (before: number, after: number) =>
  (Math.round(after * 100) - Math.round(before * 100)) / 100;

/** Paise only when two different amounts would otherwise read as the same rupee figure. */
function moneyDecimals(before: number | null, after: number | null): number {
  if (before === null || after === null || before === after) return 0;
  return formatIndianNumber(before) === formatIndianNumber(after) ? 2 : 0;
}

/**
 * What a figure is now, what it becomes, and the difference in words a person can check at a glance.
 * A figure that stays the same is printed once.
 */
export const BeforeAfter: React.FC<{
  before: string | null | undefined;
  after: string | null | undefined;
  /** Money, or plain units with every digit they have. */
  money?: boolean;
  /** The exact difference, when the API sends one. */
  delta?: string | null;
  privacy: boolean;
  /** Nothing is being changed yet, so only the current figure means something. */
  currentOnly?: boolean;
}> = ({ before, after, money = false, delta, privacy, currentOnly = false }) => {
  const b = num(before);
  const a = num(after);
  const diff = delta != null ? Number(delta) : b !== null && a !== null ? (money ? rupeeDiff(b, a) : a - b) : null;
  // A difference too small to print is no change to the person reading it.
  const same = b === a || diff === 0;
  const decimals = moneyDecimals(b, a);
  const show = (value: string | null | undefined) =>
    money ? <Money value={value} privacy={privacy} decimals={decimals} /> : groupDigits(value ?? "—");

  return (
    <>
      <div>
        {!same && !currentOnly && (
          <>
            <span className="text-ink-muted">{show(before)}</span>{" "}
            <span className="text-ink-muted" aria-label="becomes">→</span>{" "}
          </>
        )}
        <span className="font-semibold whitespace-nowrap">{show(after)}</span>
      </div>
      {!currentOnly && (
        <div className={`text-xs ${same ? "text-ink-muted" : "font-semibold"}`}>
          {same ? (
            b === null ? "Not known" : "No change"
          ) : diff === null ? (
            a === null ? "No longer known" : "Now known"
          ) : (
            <>
              {diff > 0 ? "+" : "−"}
              {money ? (
                <Money value={Math.abs(diff)} privacy={privacy} decimals={decimals} />
              ) : (
                groupDigits((delta ?? String(diff)).replace(/^[+-]/, ""))
              )}
            </>
          )}
        </div>
      )}
    </>
  );
};

const Figure: React.FC<
  React.ComponentProps<typeof BeforeAfter> & {
    label: string;
    /** Label above the figure instead of beside it, when the box has room for columns. */
    columns: boolean;
  }
> = ({ label, columns, ...figure }) => (
  <div
    className={`flex items-baseline justify-between gap-3 ${columns ? "@2xl:block @2xl:w-44 @2xl:text-right" : ""}`}
  >
    <dt className="text-xs text-ink-muted">{label}</dt>
    <dd
      className={`flex flex-wrap items-baseline justify-end gap-x-2 text-right tabular-nums ${columns ? "@2xl:block" : ""}`}
    >
      <BeforeAfter {...figure} />
    </dd>
  </div>
);

/** Each holding a proposed change touches, with its figures before and after. */
export const HoldingImpactList: React.FC<{
  impacts: HoldingImpactDto[];
  privacy: boolean;
  currentOnly?: boolean;
  /** What the screen already says about the change. An ISIN printed there isn't repeated. */
  saidAbove?: string;
}> = ({ impacts, privacy, currentOnly = false, saidAbove = "" }) => {
  const sameName = (imp: HoldingImpactDto) =>
    impacts.some((o) => o.instrument_name === imp.instrument_name && o.isin !== imp.isin);
  return (
    <ul className="@container border border-rule rounded-box bg-surface divide-y divide-rule text-sm">
      {impacts.map((imp) => {
        const cash = imp.impact_kind === "cash";
        const custom = imp.impact_kind === "custom" && Boolean(imp.before_value || imp.after_value);
        // A flat or a painting is always "1 unit": say so only when that changes.
        const showUnits = !custom || num(imp.before_units) !== num(imp.after_units);
        const columns = !(custom && showUnits);
        const figure = { privacy, currentOnly, columns };
        const moves = (before: string | null | undefined, after: string | null | undefined) =>
          currentOnly || num(before) !== num(after);
        const unitsMove = showUnits && moves(imp.before_units, imp.after_units);
        const valueMoves = custom && moves(imp.before_value ?? "0.00", imp.after_value ?? "0.00");
        const costMoves = moves(imp.before_cost, imp.after_cost);
        return (
          <li
            key={`${imp.account_id}-${imp.instrument_id}`}
            className={`p-3 space-y-1.5 ${columns ? "@2xl:flex @2xl:items-start @2xl:gap-6 @2xl:space-y-0" : ""}`}
          >
            <div className="min-w-0 flex-1">
              <div className="font-semibold">{imp.instrument_name}</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-ink-muted">
                <span>{imp.account_label}</span>
                {imp.owner_pan_masked ? (
                  <PanText pan={imp.owner_pan_masked} privacy={privacy} />
                ) : (
                  <span>Unassigned</span>
                )}
                {imp.isin && (sameName(imp) || !saidAbove.includes(imp.isin)) && (
                  <span className="font-mono-code">{imp.isin}</span>
                )}
              </div>
            </div>
            <dl
              className={`space-y-1 ${columns ? "@2xl:flex @2xl:shrink-0 @2xl:gap-6 @2xl:space-y-0" : ""}`}
            >
              {unitsMove && (
                <Figure
                  {...figure}
                  label={cash ? "Balance" : "Units"}
                  money={cash}
                  before={imp.before_units}
                  after={imp.after_units}
                  delta={imp.delta_units}
                />
              )}
              {valueMoves && (
                <Figure
                  {...figure}
                  label="Stated value"
                  money
                  before={imp.before_value ?? "0.00"}
                  after={imp.after_value ?? "0.00"}
                  delta={imp.delta_value}
                />
              )}
              {costMoves && (
                <Figure {...figure} label="Cost" money before={imp.before_cost} after={imp.after_cost} />
              )}
              {!unitsMove && !valueMoves && !costMoves && (
                <div>
                  <dt className="sr-only">Figures</dt>
                  <dd className="text-xs text-ink-muted">No change</dd>
                </div>
              )}
            </dl>
          </li>
        );
      })}
    </ul>
  );
};
