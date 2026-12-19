/** Masks every rupee amount in free text (sentences, notes, reasons) for privacy mode. */
export function maskInrText(text: string): string {
  return text.replace(/₹\s*[\d,]+(?:\.\d+)?(?:\s*(?:Cr|L|K)\b)?/g, "₹••••");
}
