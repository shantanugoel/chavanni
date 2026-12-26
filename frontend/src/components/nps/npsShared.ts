import type { components } from "../../api/schema";

export type MetaResponse = components["schemas"]["MetaResponse"];
export type NpsSummaryResponse = components["schemas"]["NpsSummaryResponse"];
export type NpsAccount = NpsSummaryResponse["accounts"][number];
export type NpsHolding = NpsSummaryResponse["holdings"][number];
export type NpsEvent = NpsSummaryResponse["events"][number];
export type NpsPan = MetaResponse["pans"][number];

export const accountsForHolding = (
  accounts: NpsAccount[],
  holding: NpsHolding | undefined
): NpsAccount[] =>
  !holding
    ? []
    : accounts.filter(
        (a) =>
          (holding.owner_pans ?? []).includes(a.owner_pan) &&
          (!holding.nps_details?.tier || a.tier === holding.nps_details.tier)
      );
