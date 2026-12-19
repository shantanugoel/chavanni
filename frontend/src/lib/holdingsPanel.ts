import type { components } from "../api/schema";

type RecentEventDto = components["schemas"]["RecentEventDto"];

/** Events whose purchase date can differ from the date the statement recorded them. */
export const ACQUIRED_ON_EVENT_TYPES = new Set(["OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"]);

/** Whether a stored event still lacks a real cost or purchase date. */
export function needsCostOrDate(ev: Pick<RecentEventDto, "quality_reasons">): boolean {
  return (ev.quality_reasons?.length ?? 0) > 0;
}
