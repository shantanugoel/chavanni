import type { components } from "../api/schema";
import { manualFieldPlan } from "./manualEntry";

type RecentEventDto = components["schemas"]["RecentEventDto"];

/** Events whose purchase date can differ from the date the statement recorded them. */
export const ACQUIRED_ON_EVENT_TYPES = new Set(["OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"]);

/** Whether a stored event still lacks a real cost or purchase date. */
export function needsCostOrDate(ev: Pick<RecentEventDto, "quality_reasons">): boolean {
  return (ev.quality_reasons?.length ?? 0) > 0;
}

export function isFdSnapshot(ev: Pick<RecentEventDto, "event_type" | "instrument_kind">): boolean {
  return ev.instrument_kind === "fixed_deposit" && ev.event_type === "VALUATION";
}

/** Whether a row's stored quantity and price are placeholders rather than traded units. */
export function hidesEventUnitsAndPrice(
  ev: Pick<RecentEventDto, "event_type" | "instrument_kind">
): boolean {
  return manualFieldPlan(ev.instrument_kind ?? "", ev.event_type).mode === "amount";
}

export function eventEditDisabledReason(
  ev: Pick<RecentEventDto, "event_type" | "instrument_kind" | "nps_scheme_change">
): string | undefined {
  if (isFdSnapshot(ev)) return "Upload a corrected FD snapshot to change this balance";
  if (ev.nps_scheme_change) return "Scheme change rows must be deleted and entered again";
}

/** Whether the Amount column should show a rupee figure rather than an em dash.
 *
 * A matched transfer or an NPS scheme change carries cost from other rows and has no amount of
 * its own; showing ₹0.00 would pretend the cost was zero. A zero-cost purchase that is not a
 * priced entry is already marked cost unknown.
 */
export function showsEventAmount(
  ev: Pick<RecentEventDto, "amount" | "event_type" | "instrument_kind" | "nps_scheme_change" | "cost_known">
): boolean {
  if (isFdSnapshot(ev)) return true;
  if (!ev.cost_known) return false;
  return Number(ev.amount) !== 0;
}

/** What a fix link asks the holding panel to open: a cost, a newer value, a price, or a 31 Jan 2018 value. */
export type HoldingFix = "cost" | "value" | "fmv" | "price";

export function holdingFixIn(params: URLSearchParams): HoldingFix | null {
  if (params.get("fmv") === "1") return "fmv";
  const fix = params.get("fix");
  return fix === "cost" || fix === "value" || fix === "price" ? fix : null;
}
