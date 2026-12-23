/** Currencies a deposit can be held in, and how their amounts and INR rates are written. */

export interface CurrencyInfo {
  code: string;
  name: string;
  /** Written before an amount, including any trailing space. */
  prefix: string;
  decimals: number;
}

const currency = (code: string, name: string, decimals = 2, prefix = `${code} `): CurrencyInfo => ({
  code,
  name,
  prefix,
  decimals,
});

export const CURRENCIES: readonly CurrencyInfo[] = [
  currency("INR", "Indian rupee", 2, "₹"),
  currency("USD", "US dollar", 2, "$"),
  currency("EUR", "Euro", 2, "€"),
  currency("GBP", "British pound", 2, "£"),
  currency("JPY", "Japanese yen", 0, "¥"),
  currency("AUD", "Australian dollar", 2, "A$"),
  currency("CAD", "Canadian dollar", 2, "C$"),
  currency("SGD", "Singapore dollar", 2, "S$"),
  currency("CHF", "Swiss franc"),
  currency("AED", "UAE dirham"),
  currency("SAR", "Saudi riyal"),
  currency("QAR", "Qatari riyal"),
  currency("KWD", "Kuwaiti dinar", 3),
  currency("OMR", "Omani rial", 3),
  currency("BHD", "Bahraini dinar", 3),
];

export function currencyInfo(code: string | null | undefined): CurrencyInfo {
  const normalized = (code || "INR").toUpperCase();
  return CURRENCIES.find((c) => c.code === normalized) ?? currency(normalized, normalized);
}

export function isForeignCurrency(code: string | null | undefined): boolean {
  return currencyInfo(code).code !== "INR";
}

/** A foreign amount's digits (no sign or symbol), grouped the international way. */
export function formatForeignNumber(
  num: number,
  code: string,
  options: { compact?: boolean } = {}
): string {
  const abs = Math.abs(num);
  if (options.compact) {
    if (abs >= 1e9) return `${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${(abs / 1e6).toFixed(2)}M`;
  }
  const { decimals } = currencyInfo(code);
  return abs.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

/** Rupees for one unit of a currency, e.g. "₹92.80" or "₹0.5923". */
export function formatFxRate(rate: string | number): string {
  return `₹${Number(rate).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 4,
  })}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "22 Dec 2026" from an ISO date; anything else is returned unchanged. */
export function formatRateDate(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  const month = match ? MONTHS[Number(match[2]) - 1] : undefined;
  return match && month ? `${Number(match[3])} ${month} ${match[1]}` : iso;
}
