import type { components } from "../api/schema";

type AccountDto = components["schemas"]["AccountDto"];

/** The kinds of account each asset can be entered in by hand; the server checks the same. */
function accountKinds(assetKind: string): string[] {
  if (assetKind === "nps") return [];
  if (["epf", "ppf", "custom"].includes(assetKind)) return ["fixed_income"];
  return assetKind === "mutual_fund" ? ["mf_folio", "demat", "broker"] : ["demat", "broker"];
}

/** The accounts of this person that can hold this kind of asset. */
export function manualAccountChoices(
  accounts: AccountDto[],
  pan: string,
  assetKind: string
): AccountDto[] {
  const kinds = accountKinds(assetKind);
  return accounts.filter((a) => a.owner_pan === pan && kinds.includes(a.kind));
}

/** The picked account, or "" when it no longer fits the chosen person and asset kind. */
export function chosenAccountId(
  accounts: AccountDto[],
  form: { pan: string; kind: string; account_id: string }
): string {
  const fits = manualAccountChoices(accounts, form.pan, form.kind).some(
    (a) => String(a.id) === form.account_id
  );
  return fits ? form.account_id : "";
}


const EVENT_TYPES_BY_KIND: Record<string, string[]> = {
  equity: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT"],
  etf: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT"],
  mutual_fund: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND", "TRANSFER_IN", "TRANSFER_OUT"],
  custom: ["BUY", "SELL", "VALUATION", "TRANSFER_IN", "TRANSFER_OUT"],
  sgb: ["SGB_ISSUE", "BUY", "SELL", "OPENING_LOT", "INTEREST", "TRANSFER_IN", "TRANSFER_OUT"],
  epf: [
    "CONTRIBUTION",
    "INTEREST",
    "VALUATION",
    "OPENING_LOT",
    "WITHDRAWAL",
    "TRANSFER_IN",
    "TRANSFER_OUT",
  ],
  ppf: [
    "CONTRIBUTION",
    "INTEREST",
    "VALUATION",
    "OPENING_LOT",
    "WITHDRAWAL",
    "TRANSFER_IN",
    "TRANSFER_OUT",
  ],
  nps: ["BUY"],
};

/** The event types the entry form offers for one asset kind (all accepted by the server). */
export function eventTypesForKind(kind: string): string[] {
  return EVENT_TYPES_BY_KIND[kind] ?? EVENT_TYPES_BY_KIND.equity;
}

/** The event type for a kind: keep the current one when it fits, otherwise use that kind's default. */
export function eventTypeForKind(kind: string, current: string): string {
  if (kind === "sgb") return "SGB_ISSUE";
  const allowed = eventTypesForKind(kind);
  if (allowed.includes(current)) return current;
  if (kind === "epf" || kind === "ppf") return "CONTRIBUTION";
  return "BUY";
}
