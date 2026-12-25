import type { components } from "../api/schema";
import type { ManualFormState } from "../components/holdings/ManualEventFields";
import { chosenAccountId, eventTypesForKind } from "./manualAccounts";
import { manualFieldPlan, showsInstrumentIdentifiers } from "./manualEntry";
import { nextMonthly } from "./monthly";

type RecentEventDto = components["schemas"]["RecentEventDto"];
type AccountDto = components["schemas"]["AccountDto"];
type HoldingDto = components["schemas"]["HoldingDto"];

const KINDS = ["equity", "etf", "mutual_fund", "sgb", "epf", "ppf", "fixed_deposit", "custom"];
/** Opening balances, values and transfers happen once, so a copy of one is never right. */
const TYPES = ["BUY", "SELL", "DIVIDEND", "INTEREST", "CONTRIBUTION", "WITHDRAWAL"];

/** Why a row can't be the start of a new entry, or undefined when it can. */
export function duplicateDisabledReason(
  ev: Pick<RecentEventDto, "event_type" | "account_id" | "owner_pan">,
  { kind, isin }: Pick<HoldingDto, "kind" | "isin">,
  accounts: AccountDto[]
): string | undefined {
  if (kind === "nps") return "Add NPS contributions under NPS in Holdings";
  if (!KINDS.includes(kind) || !TYPES.includes(ev.event_type) || !eventTypesForKind(kind).includes(ev.event_type)) {
    return "This kind of transaction can't be duplicated";
  }
  const account = { pan: ev.owner_pan ?? "", kind, isin: isin ?? "", account_id: String(ev.account_id ?? "") };
  if (!chosenAccountId(accounts, account)) {
    return "You can't add to this account by hand";
  }
}

/** Drop the trailing zeros the API pads numbers with. */
function plain(value: string): string {
  return value.includes(".") ? value.replace(/\.?0+$/, "") : value;
}

/**
 * The form for a new entry like this one, a month later. It copies only what can be the same on
 * another day: never a price, and for a mutual fund not the units either. Fees are left out
 * because the form doesn't show them.
 */
export function duplicateForm(
  ev: RecentEventDto,
  holding: Pick<HoldingDto, "kind" | "name" | "isin" | "ticker">,
  today: string
): Partial<ManualFormState> {
  const inUnits = manualFieldPlan(holding.kind, ev.event_type).mode === "units";
  const isFund = holding.kind === "mutual_fund";
  const amountKnown = ev.cost_known && Number(ev.amount) !== 0;
  const nextMonth = nextMonthly(ev.trade_date, 1);
  return {
    pan: ev.owner_pan ?? "",
    account_id: String(ev.account_id ?? ""),
    kind: holding.kind,
    name: holding.name,
    isin: showsInstrumentIdentifiers(holding.kind) ? holding.isin ?? "" : "",
    ticker: holding.ticker ?? "",
    event_type: ev.event_type,
    currency: ev.currency || "INR",
    trade_date: nextMonth > today ? today : nextMonth,
    quantity: inUnits ? (isFund ? "" : plain(ev.quantity)) : "1",
    price: "",
    amount: amountKnown && (!inUnits || isFund) ? plain(ev.amount) : "",
    foreign_tax_withheld: ev.foreign_tax_withheld ? plain(ev.foreign_tax_withheld) : "",
    dividend_tax_date: "",
    dividend_tax_country: ev.dividend_tax_country ?? "",
    employee_amount: ev.employee_amount ? plain(ev.employee_amount) : "",
    employer_amount: ev.employer_amount ? plain(ev.employer_amount) : "",
  };
}
