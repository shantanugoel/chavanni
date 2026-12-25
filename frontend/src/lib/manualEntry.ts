/** Pure field rules for the manual transaction form. */

import { isBalanceAsset } from "./manualAccounts.ts";

export const CATALOG_SEARCH_KINDS = ["equity", "etf", "mutual_fund", "sgb"] as const;
export const INR_ONLY_KINDS = new Set(["epf", "ppf", "nps", "fixed_deposit", "sgb"]);

export function currencySymbol(currency?: string | null): string {
  const code = (currency || "INR").trim().toUpperCase();
  if (code === "INR") return "₹";
  if (code === "USD") return "$";
  return code;
}

/** Whether the chosen asset kind and currency can be looked up in the NSE / AMFI catalog. */
export function supportsCatalogSearch(kind: string, currency = "INR"): boolean {
  if ((currency || "INR").trim().toUpperCase() !== "INR") return false;
  return (CATALOG_SEARCH_KINDS as readonly string[]).includes(kind);
}

/** ISIN and ticker apply to market instruments and custom demat assets. */
export function showsInstrumentIdentifiers(kind: string): boolean {
  return !isBalanceAsset(kind);
}

export function catalogSearchPlaceholder(kind: string): string {
  switch (kind) {
    case "etf":
      return "Search ETFs by name, ISIN, or ticker…";
    case "mutual_fund":
      return "Search mutual funds by name, ISIN, or AMFI code…";
    case "sgb":
      return "Search SGBs by name, ISIN, or ticker…";
    default:
      return "Search Indian stocks by name, ISIN, or ticker…";
  }
}

export function instrumentNamePlaceholder(kind: string): string {
  switch (kind) {
    case "epf":
      return "e.g. EPF account";
    case "ppf":
      return "e.g. PPF account";
    case "fixed_deposit":
      return "e.g. Example Bank FD 1";
    case "custom":
      return "e.g. Plot in Pune or Gold coins";
    default:
      return "e.g. HDFC Bank Ltd";
  }
}

export function manualPanelTitle(duplicate: boolean): string {
  return duplicate ? "Duplicate transaction" : "Add manual transaction or asset";
}

export type ManualAmountMode = "units" | "amount" | "custom_valuation";

export interface ManualFieldPlan {
  mode: ManualAmountMode;
  showQuantity: boolean;
  showPrice: boolean;
  quantityLabel: string;
  amountLabel: string;
  amountRequired: boolean;
  amountPlaceholder: string;
  showComputedTotal: boolean;
}

const CASH_AMOUNT_LABELS: Record<string, string> = {
  CONTRIBUTION: "Contribution amount (₹)",
  INTEREST: "Interest amount (₹)",
  WITHDRAWAL: "Withdrawal amount (₹)",
  VALUATION: "Current value / balance (₹)",
  OPENING_LOT: "Opening balance (₹)",
};

const FIXED_DEPOSIT_AMOUNT_LABELS: Record<string, string> = {
  CONTRIBUTION: "Principal deposited (₹)",
  INTEREST: "Interest credited to the deposit (₹)",
};

/** The fields and labels that fit one asset kind, event type, and currency. */
export function manualFieldPlan(
  kind: string,
  eventType: string,
  currency = "INR"
): ManualFieldPlan {
  const ev = eventType.toUpperCase();
  const sym = currencySymbol(currency);

  if (isBalanceAsset(kind)) {
    return {
      mode: "amount",
      showQuantity: false,
      showPrice: false,
      quantityLabel: "Quantity",
      amountLabel:
        (kind === "fixed_deposit" ? FIXED_DEPOSIT_AMOUNT_LABELS[ev] : undefined) ??
        CASH_AMOUNT_LABELS[ev] ??
        `Amount (${sym})`,
      amountRequired: true,
      amountPlaceholder: "0.00",
      showComputedTotal: false,
    };
  }

  if (ev === "DIVIDEND" || (kind === "sgb" && ev === "INTEREST")) {
    return {
      mode: "amount",
      showQuantity: false,
      showPrice: false,
      quantityLabel: "Quantity",
      amountLabel: ev === "DIVIDEND" ? `Dividend amount (${sym})` : `Interest amount (${sym})`,
      amountRequired: true,
      amountPlaceholder: "0.00",
      showComputedTotal: false,
    };
  }

  if (kind === "custom" && ev === "VALUATION") {
    return {
      mode: "custom_valuation",
      showQuantity: true,
      showPrice: false,
      quantityLabel: "Units",
      amountLabel: `Stated value (${sym})`,
      amountRequired: true,
      amountPlaceholder: "Enter value",
      showComputedTotal: false,
    };
  }

  return {
    mode: "units",
    showQuantity: true,
    showPrice: true,
    quantityLabel: "Quantity",
    amountLabel: `Total amount (${sym})`,
    amountRequired: kind === "custom",
    amountPlaceholder: kind === "custom" ? "Enter amount" : "Auto qty × price",
    showComputedTotal: kind !== "custom",
  };
}

/** Whether the same entry can be added on several dates at once; the server checks the same. */
export function canRepeatMonthly(kind: string, eventType: string): boolean {
  return isBalanceAsset(kind) && ["CONTRIBUTION", "INTEREST"].includes(eventType.toUpperCase());
}

/** Quantity sent for a hidden quantity field. */
export function submittedQuantity(plan: ManualFieldPlan, quantity: string): string {
  return plan.showQuantity ? quantity : "1";
}

/** Price sent for a hidden price field (EPF/PPF opening balances need price = amount). */
export function submittedPrice(
  plan: ManualFieldPlan,
  kind: string,
  eventType: string,
  amount: string,
  price: string
): string {
  if (plan.showPrice) return price;
  if ((kind === "epf" || kind === "ppf") && eventType.toUpperCase() === "OPENING_LOT") {
    return amount.trim() || "0";
  }
  return "1";
}
