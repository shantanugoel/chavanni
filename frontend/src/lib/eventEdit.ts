/**
 * Pure helpers for the event edit forms (issue #74).
 *
 * Validation messages for amounts and dates come from the API so the forms and other API clients
 * see the same words. The form only normalizes valid Indian/Western digit grouping; anything else
 * is sent as typed so the API rejects it with its own message.
 */

/** PATCH /api/events/{id}. Fields left out keep their current value. */
export interface EventEditPayload {
  event_type?: string;
  trade_date?: string;
  quantity?: string;
  price?: string;
  amount?: string;
  fees?: string;
  /** True: amount + fees are what was paid (the cost is known). */
  cost_known?: boolean;
  /** Real purchase date of an opening balance or transfer in; "" clears it. */
  acquired_on?: string;
}

/** The fields shown in the edit transaction form. */
export interface EventFormValues {
  event_type: string;
  trade_date: string;
  quantity: string;
  price: string;
  amount: string;
  fees: string;
}

/** Snapshot the editable fields of an event for change detection. */
export function eventFormValues(ev: EventFormValues): EventFormValues {
  return {
    event_type: ev.event_type,
    trade_date: ev.trade_date,
    quantity: ev.quantity,
    price: ev.price,
    amount: ev.amount,
    fees: ev.fees,
  };
}

/**
 * Fields that differ from the original event. Sending only changed fields keeps a quantity-only
 * edit a quantity-only PATCH, so the API recomputes the price from the existing amount.
 */
export function changedEventFields(
  original: EventFormValues,
  draft: EventFormValues
): Partial<EventFormValues> {
  const out: Partial<EventFormValues> = {};
  for (const key of Object.keys(original) as (keyof EventFormValues)[]) {
    if (draft[key] !== original[key]) out[key] = draft[key];
  }
  return out;
}

/**
 * Strip a leading rupee sign and valid digit grouping ("1,20,000.50", "120,000.50") into the
 * plain decimal the API takes. Anything else is returned unchanged so the API's error message is
 * shown exactly as an API client would get it.
 */
export function rupeesInput(text: string): string {
  const t = text.trim().replace(/^₹\s*/, "");
  const plain = /^\d+(\.\d+)?$/;
  const indian = /^\d{1,2}(,\d{2})*,\d{3}(\.\d+)?$/; // 1,20,000.50
  const western = /^\d{1,3}(,\d{3})+(\.\d+)?$/; // 120,000.50
  if (plain.test(t)) return t;
  if (indian.test(t) || western.test(t)) return t.replace(/,/g, "");
  return t;
}

const PLAIN_INPUT = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/;

function parseInputNumber(text: string): number | null {
  const plain = rupeesInput(text);
  if (!PLAIN_INPUT.test(plain)) return null;
  const num = Number(plain);
  return Number.isFinite(num) ? num : null;
}

function formatRupees(value: number): string {
  return `₹${value.toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

/** "Price will become ₹5,580.00" from an amount (total) and quantity. */
export function derivedPriceHint(amountText: string, quantityText: string): string | null {
  const amount = parseInputNumber(amountText);
  const qty = parseInputNumber(quantityText);
  if (amount === null || qty === null || amount < 0 || qty <= 0) return null;
  const price = amount / qty;
  if (!Number.isFinite(price)) return null;
  return `Price will become ${formatRupees(price)}`;
}

/** "Amount will become ₹8,37,000.00" from a quantity and price. */
export function derivedAmountHint(quantityText: string, priceText: string): string | null {
  const qty = parseInputNumber(quantityText);
  const price = parseInputNumber(priceText);
  if (qty === null || price === null || qty <= 0 || price < 0) return null;
  const amount = qty * price;
  if (!Number.isFinite(amount)) return null;
  return `Amount will become ${formatRupees(amount)}`;
}

/**
 * Live hint for the edit form, mirroring the API's BUY/SELL rules:
 * price-only derives amount; quantity/amount-only derives price.
 */
export function eventEditHint(
  original: EventFormValues,
  draft: EventFormValues
): string | null {
  const changed = changedEventFields(original, draft);
  const has = (key: keyof EventFormValues) =>
    Object.prototype.hasOwnProperty.call(changed, key);
  const evType = (draft.event_type || original.event_type).trim().toUpperCase();
  const changedQty = has("quantity");
  const changedPrice = has("price");
  const changedAmount = has("amount");
  if (evType === "BUY" || evType === "SELL") {
    if (changedPrice && changedAmount) return null;
    if (changedPrice) return derivedAmountHint(draft.quantity, draft.price);
    if (changedQty || changedAmount) return derivedPriceHint(draft.amount, draft.quantity);
    return null;
  }
  if (!changedPrice && (changedQty || changedAmount)) {
    return derivedPriceHint(draft.amount, draft.quantity);
  }
  return null;
}
