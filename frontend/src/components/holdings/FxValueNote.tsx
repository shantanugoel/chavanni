import React from "react";
import type { components } from "../../api/schema";
import { formatFxRate, formatRateDate } from "../../lib/fx";
import { Money } from "../money/Money";

type HoldingDto = components["schemas"]["HoldingDto"];

/** What a fixed deposit's row is called; foreign-currency ones are RFC deposits. */
export function depositKindLabel(holding: Pick<HoldingDto, "native_currency">): string {
  return holding.native_currency ? `RFC deposit · ${holding.native_currency}` : "Fixed Deposit";
}

/**
 * Under a foreign deposit's INR value: its balance × the latest rate, then the rate's source and
 * date. The rate is public, so it stays visible in privacy mode while the balance is hidden.
 */
export const FxValueNote: React.FC<{
  holding: Pick<
    HoldingDto,
    "native_currency" | "native_balance" | "fx_rate" | "fx_rate_date" | "fx_rate_source"
  >;
  privacy: boolean;
  /** Keep each part on one line; for the desktop table, which scrolls sideways. */
  nowrap?: boolean;
}> = ({ holding, privacy, nowrap = false }) => {
  const code = holding.native_currency;
  if (!code) return null;
  const note = `block text-[10.5px] leading-snug font-normal text-[var(--cv-ink-muted)] ${nowrap ? "whitespace-nowrap" : ""}`;
  if (!holding.fx_rate) return <span className={note}>No {code} rate yet</span>;
  const provenance = [
    holding.fx_rate_source,
    holding.fx_rate_date && formatRateDate(holding.fx_rate_date),
  ]
    .filter(Boolean)
    .join(", ");
  return (
    <span className={note}>
      <span className="block">
        <Money value={holding.native_balance} currency={code} privacy={privacy} />{" "}
        <span className="whitespace-nowrap">× {formatFxRate(holding.fx_rate)}</span>
      </span>
      <span className="block">{provenance}</span>
    </span>
  );
};
