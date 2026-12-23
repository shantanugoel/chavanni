/** Masks foreign-currency amounts ("$1,000", "AED 50.00") in free text. */
export function maskForeignText(text: string): string {
  return text.replace(
    /((?:[ACS]\$|[$€£¥])\s*|\b(?:USD|EUR|GBP|JPY|AUD|CAD|SGD|CHF|AED|SAR|QAR|KWD|OMR|BHD)\s+)\d[\d,]*(?:\.\d+)?/g,
    "$1••••"
  );
}

/** Masks every money amount in free text (sentences, notes, reasons) for privacy mode. */
export function maskInrText(text: string): string {
  return maskForeignText(text).replace(/₹\s*[\d,]+(?:\.\d+)?(?:\s*(?:Cr|L|K)\b)?/g, "₹••••");
}
