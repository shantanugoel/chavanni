/**
 * An amount as people say it: 5.50 K with two decimals, then three figures, 28.4 L, 1.25 L, 4.60 Cr.
 * That is never more than about half a percent off. Null below a thousand, which is short already.
 */
export function shortAmount(num: number): { figure: string; unit: "K" | "L" | "Cr" } | null {
  const abs = Math.abs(num);
  // Each limit is where rounding would reach the next size up: 99,996 would read 100.00 K, a lakh.
  if (abs < 999.5) return null;
  if (abs < 99_995) return { figure: inUnits(abs, 1e3, 2), unit: "K" };
  if (abs < 9.995e5) return { figure: inUnits(abs, 1e5, 2), unit: "L" };
  if (abs < 99.95e5) return { figure: inUnits(abs, 1e5, 1), unit: "L" };
  if (abs < 9.995e7) return { figure: inUnits(abs, 1e7, 2), unit: "Cr" };
  if (abs < 99.95e7) return { figure: inUnits(abs, 1e7, 1), unit: "Cr" };
  return { figure: Math.round(abs / 1e7).toLocaleString("en-IN"), unit: "Cr" };
}

/** Rounds before dividing, because 7425 / 1000 is stored a hair under 7.425 and would print 7.42. */
function inUnits(abs: number, unit: number, decimals: number): string {
  const steps = 10 ** decimals;
  return (Math.round(abs / (unit / steps)) / steps).toFixed(decimals);
}

/** A whole rupee amount, without a comma that belongs to the sentence, and not one that is short already. */
const FULL_INR = /₹\s?(\d+(?:,\d+)*(?:\.\d+)?)(?!\d|,\d|\.\d|\s?(?:k|thousand|l|lacs?|lakhs?|cr|crores?)\b)/gi;

/** Shortens the amounts inside a sentence that arrives ready-made, such as a note on Summary. */
export function shortenInrText(text: string): string {
  return text.replace(FULL_INR, (whole, digits: string) => {
    const short = shortAmount(Number(digits.replace(/,/g, "")));
    return short ? `₹${short.figure}\u00a0${short.unit}` : whole;
  });
}
