/**
 * Pure helpers for the event edit forms (issue #74).
 *
 * Validation messages for amounts and dates come from the API so the forms and other API clients
 * see the same words. The Edit Transaction live hint uses the same strict plain-decimal rules and
 * the same fixed BUY/SELL rounding tolerance as the API:
 * |quantity x price - amount| <= quantity x 0.00005 + price x 0.0005 + 0.01.
 * CostEntryForm normalizes valid Indian/Western digit grouping before submitting, so its hint may
 * accept those grouped values too.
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
  /** True confirms a 409 shortfall (a sale or back-dated edit leaving unmatched units). */
  confirm_shortfall?: boolean;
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

type NumberCheck =
  | { ok: true; value: number; canonical: string }
  | { ok: false; error: string };

const PLAIN_DECIMAL = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/;
const EXPONENT_INPUT = /^[+-]?[0-9_.]+[eE][+-]?[0-9_]+$/;
const NON_FINITE = /^[+-]?(?:s?nan[0-9]*|inf(?:inity)?)$/i;
const MAX_INTEGER_DIGITS = 15;
const MAX_DECIMAL_PLACES = 8;

function canonicalDecimal(text: string): string {
  const negative = text.startsWith("-");
  const unsigned = text.replace(/^[+-]/, "");
  const [rawInt, rawFrac = ""] = unsigned.split(".");
  const intPart = rawInt.replace(/^0+(?=\d)/, "") || "0";
  const fracPart = rawFrac.replace(/0+$/, "");
  const isZero = intPart === "0" && fracPart === "";
  const sign = negative && !isZero ? "-" : "";
  return `${sign}${intPart}${fracPart ? `.${fracPart}` : ""}`;
}

/** Validate one numeric field with exactly the API's plain-decimal rules. */
function checkPlainDecimal(text: string, field: string): NumberCheck {
  const trimmed = text.trim();
  if (!trimmed) {
    return { ok: false, error: `The ${field} must be a number, e.g. 120000.50.` };
  }
  if (trimmed.includes(",")) {
    return { ok: false, error: `Write the ${field} without commas, e.g. 120000.50.` };
  }
  if (NON_FINITE.test(trimmed)) {
    return { ok: false, error: `The ${field} must be a finite number.` };
  }
  if (/\s/.test(trimmed)) {
    return { ok: false, error: `Write the ${field} without spaces, e.g. 120000.50.` };
  }
  if (EXPONENT_INPUT.test(trimmed)) {
    return {
      ok: false,
      error: `Write the ${field} in plain decimal notation, e.g. 120000.50, not an exponent.`,
    };
  }
  if (trimmed.includes("_")) {
    return { ok: false, error: `Write the ${field} without underscores, e.g. 120000.50.` };
  }
  if (/[^\x00-\x7F]/.test(trimmed)) {
    return { ok: false, error: `Write the ${field} using ASCII digits 0-9, e.g. 120000.50.` };
  }
  if (!PLAIN_DECIMAL.test(trimmed)) {
    return { ok: false, error: `The ${field} must be a number, e.g. 120000.50.` };
  }
  const unsigned = trimmed.replace(/^[+-]/, "");
  const [intPart, fracPart = ""] = unsigned.split(".");
  if (intPart.length > MAX_INTEGER_DIGITS) {
    return {
      ok: false,
      error: `The ${field} can have at most ${MAX_INTEGER_DIGITS} digits before the decimal point.`,
    };
  }
  if (trimmed.startsWith("-") && /[1-9]/.test(unsigned)) {
    return { ok: false, error: `The ${field} can't be negative.` };
  }
  if (fracPart.length > MAX_DECIMAL_PLACES) {
    return {
      ok: false,
      error: `The ${field} can have at most ${MAX_DECIMAL_PLACES} decimal places.`,
    };
  }
  const value = Number(trimmed);
  if (!Number.isFinite(value)) {
    return { ok: false, error: `The ${field} must be a finite number.` };
  }
  return {
    ok: true,
    value: value === 0 ? 0 : value,
    canonical: canonicalDecimal(trimmed),
  };
}

/**
 * Canonical numeric form for comparing a draft field with the stored value. The API compares a
 * numerically equal value before its 8-decimal-place bound, so a CAS price stored with many
 * decimals is unchanged when re-sent in an equivalent form (even with trailing zeros).
 */
function comparableDecimal(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  if (trimmed.includes(",")) return null;
  if (NON_FINITE.test(trimmed)) return null;
  if (/\s/.test(trimmed)) return null;
  if (EXPONENT_INPUT.test(trimmed)) return null;
  if (trimmed.includes("_")) return null;
  if (/[^\x00-\x7F]/.test(trimmed)) return null;
  if (!PLAIN_DECIMAL.test(trimmed)) return null;
  const unsigned = trimmed.replace(/^[+-]/, "");
  const [intPart] = unsigned.split(".");
  if (intPart.length > MAX_INTEGER_DIGITS) return null;
  if (trimmed.startsWith("-") && /[1-9]/.test(unsigned)) return null;
  return canonicalDecimal(trimmed);
}

/**
 * Fields that differ from the original event. Sending only changed fields keeps a quantity-only
 * edit a quantity-only PATCH, so the API recomputes the price from the existing amount. Numeric
 * values equal under the API's Decimal comparison (57.20 == 57.2000, or a long stored price sent
 * with extra trailing zeros) count as unchanged; invalid input stays in the payload so the API
 * returns its own error message.
 */
export function changedEventFields(
  original: EventFormValues,
  draft: EventFormValues
): Partial<EventFormValues> {
  const out: Partial<EventFormValues> = {};
  for (const key of Object.keys(original) as (keyof EventFormValues)[]) {
    if (draft[key] === original[key]) continue;
    if (key !== "event_type" && key !== "trade_date") {
      const a = comparableDecimal(original[key]);
      const b = comparableDecimal(draft[key]);
      if (a !== null && b !== null && a === b) continue;
    }
    out[key] = draft[key];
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

function parseNumber(text: string, field: string, allowGrouped: boolean): number | null {
  const plain = allowGrouped ? rupeesInput(text) : text;
  const checked = checkPlainDecimal(plain, field);
  return checked.ok ? checked.value : null;
}

function formatRupees(value: number): string {
  return `₹${value.toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

/** "Price will become ₹5,580.00" from an amount (total) and quantity. */
export function derivedPriceHint(amountText: string, quantityText: string): string | null {
  const amount = parseNumber(amountText, "amount", true);
  const qty = parseNumber(quantityText, "quantity", true);
  if (amount === null || qty === null || amount < 0 || qty <= 0) return null;
  const price = amount / qty;
  if (!Number.isFinite(price)) return null;
  return `Price will become ${formatRupees(price)}`;
}

/** "Amount will become ₹8,37,000.00" from a quantity and price. */
export function derivedAmountHint(quantityText: string, priceText: string): string | null {
  const qty = parseNumber(quantityText, "quantity", true);
  const price = parseNumber(priceText, "price", true);
  if (qty === null || price === null || qty <= 0 || price < 0) return null;
  const amount = qty * price;
  if (!Number.isFinite(amount)) return null;
  return `Amount will become ${formatRupees(amount)}`;
}

function derivedPriceHintStrict(amountText: string, quantityText: string): string | null {
  const amount = parseNumber(amountText, "amount", false);
  const qty = parseNumber(quantityText, "quantity", false);
  if (amount === null || qty === null || amount < 0 || qty <= 0) return null;
  const price = amount / qty;
  if (!Number.isFinite(price)) return null;
  return `Price will become ${formatRupees(price)}`;
}

function derivedAmountHintStrict(quantityText: string, priceText: string): string | null {
  const qty = parseNumber(quantityText, "quantity", false);
  const price = parseNumber(priceText, "price", false);
  if (qty === null || price === null || qty <= 0 || price < 0) return null;
  const amount = qty * price;
  if (!Number.isFinite(amount)) return null;
  return `Amount will become ${formatRupees(amount)}`;
}

// Keep these messages and the tolerance in sync with src/chavanni/core/ledger/mutations.py.
const BUY_SELL_MISMATCH =
  "The amount doesn't match quantity × price. Change the quantity, price or amount so they agree.";
const PRICE_ZERO_FOR_AMOUNT = "The price must be greater than zero when the amount is not zero.";
const DERIVED_PRICE_ZERO =
  "The price would round to zero. Increase the amount or decrease the quantity.";
const DERIVED_AMOUNT_ZERO = "The amount would round to zero. Increase the quantity or price.";
const QUANTITY_ZERO = "The quantity must be greater than zero for a buy or sell.";

// Exact fixed-point arithmetic: scale every input to 8 decimal places (API bound), then compare
// |q x p - a| against q x 0.00005 + p x 0.0005 + 0.01 using the common scale squared (1e16).
const SCALE = 100_000_000n;
const PRICE_ROUNDING_FACTOR = 5_000n; // 0.00005 * 1e16 / 1e8
const UNIT_ROUNDING_FACTOR = 50_000n; // 0.0005 * 1e16 / 1e8
const MIN_TOLERANCE_SCALED = 100_000_000_000_000n; // 0.01 * 1e16

function scaledDecimal(text: string): bigint | null {
  const canonical = canonicalDecimal(text.trim());
  if (canonical.startsWith("-")) return null;
  const [intPart, fracPart = ""] = canonical.split(".");
  if (!/^[0-9]+$/.test(intPart) || !/^[0-9]*$/.test(fracPart)) return null;
  if (fracPart.length > MAX_DECIMAL_PLACES) return null;
  return BigInt(intPart) * SCALE + BigInt((fracPart + "00000000").slice(0, 8));
}

/** The API's fixed BUY/SELL tolerance: |q x p - a| <= q x 0.00005 + p x 0.0005 + 0.01. */
export function buySellAmountsAgree(
  quantityText: string,
  priceText: string,
  amountText: string
): boolean | null {
  const q = scaledDecimal(quantityText);
  const p = scaledDecimal(priceText);
  const a = scaledDecimal(amountText);
  if (q === null || p === null || a === null) return null;
  const expected = q * p;
  const actual = a * SCALE;
  const diff = expected >= actual ? expected - actual : actual - expected;
  const tolerance =
    q * PRICE_ROUNDING_FACTOR + p * UNIT_ROUNDING_FACTOR + MIN_TOLERANCE_SCALED;
  return diff <= tolerance;
}

function divideRoundHalfEven(n: bigint, d: bigint): bigint {
  const q = n / d;
  const r = n % d;
  const twice = r * 2n;
  if (twice > d || (twice === d && q % 2n !== 0n)) return q + 1n;
  return q;
}

/** Derived amount scaled to 8 decimals (API quantize ROUND_HALF_EVEN), or null if unparsable. */
function scaledDerivedAmount(quantityText: string, priceText: string): bigint | null {
  const q = scaledDecimal(quantityText);
  const p = scaledDecimal(priceText);
  if (q === null || p === null) return null;
  return divideRoundHalfEven(q * p, SCALE);
}

/** Derived price scaled to 8 decimals (API quantize ROUND_HALF_EVEN), or null if unparsable. */
function scaledDerivedPrice(quantityText: string, amountText: string): bigint | null {
  const q = scaledDecimal(quantityText);
  const a = scaledDecimal(amountText);
  if (q === null || a === null || q <= 0n) return null;
  return divideRoundHalfEven(a * SCALE, q);
}

const MAX_INTEGER_SCALED = 10n ** 15n * SCALE;
const AMOUNT_TOO_LARGE = "The amount can have at most 15 digits before the decimal point.";
const PRICE_TOO_LARGE = "The price can have at most 15 digits before the decimal point.";

function derivedPriceCheck(
  quantityText: string,
  amountText: string
): { error: string | null; hint: string | null } {
  const priceScaled = scaledDerivedPrice(quantityText, amountText);
  if (priceScaled !== null && priceScaled >= MAX_INTEGER_SCALED) {
    return { error: PRICE_TOO_LARGE, hint: null };
  }
  const a = scaledDecimal(amountText);
  if (a !== null && a > 0n && priceScaled === 0n) {
    return { error: DERIVED_PRICE_ZERO, hint: null };
  }
  return { error: null, hint: derivedPriceHintStrict(amountText, quantityText) };
}

function derivedAmountCheck(
  quantityText: string,
  priceText: string
): { error: string | null; hint: string | null } {
  const amountScaled = scaledDerivedAmount(quantityText, priceText);
  if (amountScaled !== null && amountScaled >= MAX_INTEGER_SCALED) {
    return { error: AMOUNT_TOO_LARGE, hint: null };
  }
  const p = scaledDecimal(priceText);
  if (p !== null && p > 0n && amountScaled === 0n) {
    return { error: DERIVED_AMOUNT_ZERO, hint: null };
  }
  return { error: null, hint: derivedAmountHintStrict(quantityText, priceText) };
}

const PRICED_CASH_VALUE_TYPES = new Set([
  "REDEMPTION",
  "SWITCH_IN",
  "SWITCH_OUT",
  "DIVIDEND_REINVEST",
  "SGB_ISSUE",
  "RSU_VEST",
]);

/**
 * Live hint for the edit form, mirroring the API's BUY/SELL rules and fixed tolerance. Invalid
 * changed inputs show the API's own validation message instead of a derived hint (for example
 * comma-grouped input or a quantity x price mismatch).
 */
export function eventEditHint(
  original: EventFormValues,
  draft: EventFormValues
): string | null {
  const changed = changedEventFields(original, draft);
  const has = (key: keyof EventFormValues) =>
    Object.prototype.hasOwnProperty.call(changed, key);
  // Same order as the API parses numeric fields: quantity, amount, fees, price.
  for (const field of ["quantity", "amount", "fees", "price"] as const) {
    if (!has(field)) continue;
    const checked = checkPlainDecimal(draft[field], field);
    if (!checked.ok) return checked.error;
  }
  const originalType = (original.event_type || "").trim().toUpperCase();
  const evType = (draft.event_type || original.event_type).trim().toUpperCase();
  const typeChanged = evType !== originalType;
  const changedQty = has("quantity");
  const changedPrice = has("price");
  const changedAmount = has("amount");
  if (evType === "BUY" || evType === "SELL") {
    const qChecked = checkPlainDecimal(draft.quantity, "quantity");
    const pChecked = checkPlainDecimal(draft.price, "price");
    const aChecked = checkPlainDecimal(draft.amount, "amount");
    if (qChecked.ok && pChecked.ok && aChecked.ok) {
      const qPure = scaledDecimal(draft.quantity);
      const pPure = scaledDecimal(draft.price);
      const aPure = scaledDecimal(draft.amount);
      if (qPure !== null && pPure !== null && aPure !== null) {
        if (qPure <= 0n) return QUANTITY_ZERO;
        if (changedPrice && changedAmount) {
          if (aPure > 0n && pPure === 0n) return PRICE_ZERO_FOR_AMOUNT;
          if (buySellAmountsAgree(draft.quantity, draft.price, draft.amount) === false) {
            return BUY_SELL_MISMATCH;
          }
          return null;
        }
        if (changedPrice) {
          const checkedAmount = derivedAmountCheck(draft.quantity, draft.price);
          return checkedAmount.error ?? checkedAmount.hint;
        }
        if (changedQty || changedAmount) {
          const checkedPrice = derivedPriceCheck(draft.quantity, draft.amount);
          return checkedPrice.error ?? checkedPrice.hint;
        }
        if (typeChanged) {
          if (aPure > 0n && pPure === 0n) return PRICE_ZERO_FOR_AMOUNT;
          if (buySellAmountsAgree(draft.quantity, draft.price, draft.amount) === false) {
            return `Give the amount (or price) too when changing to ${evType}.`;
          }
        }
        return null;
      }
    }
    if (changedPrice && changedAmount) return null;
    if (changedPrice) return derivedAmountHintStrict(draft.quantity, draft.price);
    if (changedQty || changedAmount) return derivedPriceHintStrict(draft.amount, draft.quantity);
    return null;
  }
  if (PRICED_CASH_VALUE_TYPES.has(evType) && changedPrice && !changedAmount) {
    const checkedAmount = derivedAmountCheck(draft.quantity, draft.price);
    return checkedAmount.error ?? checkedAmount.hint;
  }
  if (!changedPrice && (changedQty || changedAmount)) {
    const checkedPrice = derivedPriceCheck(draft.quantity, draft.amount);
    return checkedPrice.error ?? checkedPrice.hint;
  }
  return null;
}

/** Confirmation text after saving an edit; a no-op save says "No changes". */
export function eventEditSavedMessage(
  original: EventFormValues,
  draft: EventFormValues,
  eventId: number,
  instrumentName: string
): string {
  if (Object.keys(changedEventFields(original, draft)).length === 0) return "No changes";
  return `Updated transaction #${eventId} (${instrumentName}).`;
}
