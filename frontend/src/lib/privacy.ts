/** Masks every money amount (₹, $, or ISO currency code) in free text for privacy mode. */
export function maskInrText(text: string): string {
  return text
    .replace(/₹\s*[\d,]+(?:\.\d+)?(?:\s*(?:Cr|L|K)\b)?/g, "₹••••")
    .replace(/\$\s*[\d,]+(?:\.\d+)?(?:\s*(?:B|M|K)\b)?/g, "$••••")
    .replace(/\b(USD|EUR|GBP|CAD|AUD|SGD|CHF|JPY|HKD)\s+[\d,]+(?:\.\d+)?\b/g, "$1 ••••");
}
