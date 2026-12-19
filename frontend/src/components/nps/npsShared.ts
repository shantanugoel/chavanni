import type { components } from "../../api/schema";

export type MetaResponse = components["schemas"]["MetaResponse"];
export type NpsSummaryResponse = components["schemas"]["NpsSummaryResponse"];
export type NpsAccount = NpsSummaryResponse["accounts"][number];
export type NpsHolding = NpsSummaryResponse["holdings"][number];
export type NpsEvent = NpsSummaryResponse["events"][number];
export type NpsPan = MetaResponse["pans"][number];

export const field =
  "mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12.5px]";
export const labelCls = "text-[11.5px] font-semibold text-[var(--cv-ink-muted)]";

export const todayIstDate = () => {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}`;
};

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
