import type { components } from "../api/schema";

type AccountDto = components["schemas"]["AccountDto"];

/** The kinds of account each asset can be entered in by hand; the server checks the same. */
function accountKinds(assetKind: string, isin?: string): string[] {
  if (assetKind === "nps") return [];
  if (assetKind === "custom") {
    return isin && isin.trim() ? ["demat", "broker"] : ["fixed_income"];
  }
  if (["epf", "ppf"].includes(assetKind)) return ["fixed_income"];
  return assetKind === "mutual_fund" ? ["mf_folio", "demat", "broker"] : ["demat", "broker"];
}

/** The accounts of this person that can hold this kind of asset. */
export function manualAccountChoices(
  accounts: AccountDto[],
  pan: string,
  assetKind: string,
  isin?: string
): AccountDto[] {
  const kinds = accountKinds(assetKind, isin);
  return accounts.filter((a) => a.owner_pan === pan && kinds.includes(a.kind));
}

/** The picked account, or "" when it no longer fits the chosen person and asset kind. */
export function chosenAccountId(
  accounts: AccountDto[],
  form: { pan: string; kind: string; account_id: string; isin?: string }
): string {
  const kinds = accountKinds(form.kind, form.isin);
  const fits = accounts
    .filter((a) => a.owner_pan === form.pan && kinds.includes(a.kind))
    .some(
    (a) => String(a.id) === form.account_id
  );
  return fits ? form.account_id : "";
}


const EVENT_TYPES_BY_KIND: Record<string, string[]> = {
  equity: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND"],
  etf: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND"],
  mutual_fund: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND"],
  custom: ["BUY", "SELL", "OPENING_LOT", "DIVIDEND"],
  sgb: ["SGB_ISSUE", "BUY", "SELL", "OPENING_LOT", "INTEREST"],
  epf: ["CONTRIBUTION", "INTEREST", "VALUATION", "OPENING_LOT"],
  ppf: ["CONTRIBUTION", "INTEREST", "VALUATION", "OPENING_LOT"],
  nps: ["BUY"],
};

/** The event type for a kind: keep the current one when it fits, otherwise use that kind's default. */
export function eventTypeForKind(kind: string, current: string): string {
  if (kind === "sgb") return "SGB_ISSUE";
  const allowed = EVENT_TYPES_BY_KIND[kind] ?? EVENT_TYPES_BY_KIND.equity;
  if (allowed.includes(current)) return current;
  if (kind === "epf" || kind === "ppf") return "CONTRIBUTION";
  return "BUY";
}
