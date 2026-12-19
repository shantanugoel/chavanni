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
