// One shared rule for adding up holdings in the UI, matching portfolio_totals() on the server.
// Invested and gain cover only holdings that have both a known cost and a price. A holding with
// no price counts only as unpriced, whatever its cost; unknown cost counts only priced holdings
// and its value is their market value.

export interface HoldingTotalsInput {
  cost_basis: string | null;
  market_value: string | null;
  /** Tax cost basis (includes bonus-stripping adjustments) when the API supplies it. */
  tax_cost_basis?: string | null;
  /** Tax unrealized gain (includes bonus-stripping cost adjustments) when the API supplies it. */
  unrealized_gain?: string | null;
}

export interface HoldingsTotals {
  netWorth: number | null;
  invested: number | null;
  gain: number | null;
  gainPct: number | null;
  costUnknownCount: number;
  costUnknownValue: number | null;
  unpricedCount: number;
}

export function holdingTotals(rows: ReadonlyArray<HoldingTotalsInput>): HoldingsTotals {
  const priced = rows.filter((h) => h.market_value !== null);
  const unpricedCount = rows.length - priced.length;
  const netWorth =
    priced.length > 0
      ? priced.reduce((sum, h) => sum + Number(h.market_value), 0)
      : rows.length === 0
      ? 0
      : null;

  const costUnknown = priced.filter((h) => h.cost_basis === null);
  const eligible = priced.filter((h) => h.cost_basis !== null);
  const invested =
    eligible.length > 0 || rows.length === 0
      ? eligible.reduce((sum, h) => sum + Number(h.cost_basis), 0)
      : null;
  const eligibleValue = eligible.reduce((sum, h) => sum + Number(h.market_value), 0);
  const useTaxGain =
    eligible.length > 0 &&
    eligible.every((h) => h.unrealized_gain !== undefined && h.unrealized_gain !== null);
  const gain =
    netWorth !== null && invested !== null && eligible.length > 0
      ? useTaxGain
        ? eligible.reduce((sum, h) => sum + Number(h.unrealized_gain), 0)
        : eligibleValue - invested
      : null;
  const useTaxCost = eligible.length > 0 && eligible.every((h) => h.tax_cost_basis !== undefined && h.tax_cost_basis !== null);
  const gainDenominator = useTaxCost
    ? eligible.reduce((sum, h) => sum + Number(h.tax_cost_basis), 0)
    : invested;
  const gainPct =
    gain !== null && gainDenominator !== null && gainDenominator > 0
      ? (gain / gainDenominator) * 100
      : null;
  const costUnknownValue =
    costUnknown.length > 0
      ? costUnknown.reduce((sum, h) => sum + Number(h.market_value), 0)
      : null;

  return {
    netWorth,
    invested,
    gain,
    gainPct,
    costUnknownCount: costUnknown.length,
    costUnknownValue,
    unpricedCount,
  };
}
