import { formatUnits } from "./units.ts";

const EVIDENCE_TEXT: Record<string, string> = {
  verified: "Verified",
  supported: "Based on secondary sources",
  unverified: "Not verified",
};

export function formatSectionRef(section: string): string {
  const text = section.trim();
  if (!text) return "";
  if (text.toUpperCase() === "IFOS") return "Income from other sources";
  if (/^s\./i.test(text)) return text;
  // Only real section numbers get an "s." prefix (not a Schedule/Rule reference or plain label).
  if (/^\d/.test(text)) return `s.${text}`;
  return text;
}

export function plainBucket(bucket: string): string {
  switch (bucket) {
    case "taxable_ifos":
      return "Taxable income";
    case "exempt_s10_34":
      return "Exempt company dividend";
    case "exempt_s10_35":
      return "Exempt fund income";
    case "not_verified_115bbda":
      return "Taxable above ₹10 lakh, not verified";
    case "epf_split":
      return "EPF interest, taxable part";
    case "exempt":
      return "Exempt";
    case "manual_foreign_income":
      return "Work out by hand (foreign currency)";
    case "foreign_dividend_needs_rate":
      return "Needs an exchange rate";
    case "foreign_income_amount_needed":
      return "Needs the right amount";
    case "unknown":
      return "Unknown";
    default:
      return bucket.replace(/_/g, " ");
  }
}

export function rowEvidence(evidence?: string | null, status?: string | null): string {
  if (evidence === "verified" || evidence === "supported" || evidence === "unverified") {
    return evidence;
  }
  if (status === "verified" || status === "supported" || status === "unverified") {
    return status;
  }
  // Never assume "verified" when no level is recorded.
  return "unverified";
}

export function evidenceLabel(evidence: string | null | undefined, unsupported?: boolean): string {
  if (unsupported) return "Unsupported";
  if (!evidence) return "Not verified";
  return EVIDENCE_TEXT[evidence] ?? "Not verified";
}

export const EMPLOYER_VALUE_LABEL = "Full market value per share used for salary tax (₹)";
export const EMPLOYER_VALUE_HELP =
  "The price you paid plus the taxed discount. Not the discount alone.";

export function costSourceLabel(source: string | null | undefined): string {
  switch (source) {
    case "actual":
      return "Actual cost paid";
    case "31-Jan-2018 value":
      return "31-Jan-2018 value (grandfathered)";
    case "user-entered":
      return "Cost entered by you";
    case "unknown":
      return "Unknown";
    case "nil":
      return "Nil (bonus shares or units)";
    case "employer's value":
      return "Employer's rupee value";
    case "market value":
      return "Market value on the vest or purchase date";
    default:
      return source || "Not recorded";
  }
}

export function lowerOrUpper(upperLimit?: boolean): string {
  return upperLimit ? " · upper limit" : "";
}

export function fmtCompactInrAxis(val: number, privacy: boolean): string {
  if (privacy) return "₹••••";
  const abs = Math.abs(val);
  if (abs >= 1e7) return `₹${(abs / 1e7).toFixed(1)}Cr`;
  if (abs >= 1e5) return `₹${(abs / 1e5).toFixed(1)}L`;
  if (abs >= 1e3) return `₹${(abs / 1e3).toFixed(0)}K`;
  return `₹${abs.toFixed(0)}`;
}

/** A note without its `docs/tax-rules.md#…` references, which only help an app or a developer. */
export function plainTaxNote(note: string): string {
  return note
    .replace(/\s*\(docs\/[^)]+\)/g, "")
    .replace(/(?:;| —) docs\/[^)]+(?=\))/g, "")
    .replace(/\s*See docs\/\S+?\.(?=\s|$)/g, "")
    .trim();
}

export function unitsLabel(val: string): string {
  const units = formatUnits(val);
  return units === "1" ? "1 unit" : `${units} units`;
}
