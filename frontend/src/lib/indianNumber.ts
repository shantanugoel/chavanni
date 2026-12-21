/** Crores with Indian digit grouping, so ₹4,549.05 Cr rather than ₹4549.05 Cr. */
export function croreText(value: number, digits = 2): string {
  return (value / 1e7).toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}
