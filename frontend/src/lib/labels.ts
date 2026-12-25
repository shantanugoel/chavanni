/** Plain words for the codes the API sends. `core/labels.py` has the same words for Python. */
export const ACCOUNT_KIND_LABELS: Record<string, string> = {
  mf_folio: "Mutual fund folio",
  demat: "Demat",
  broker: "Broker",
  fixed_income: "EPF, PPF or deposit",
  manual: "Entered by hand",
  nps: "NPS",
};

export const INSTRUMENT_KIND_LABELS: Record<string, string> = {
  equity: "Share",
  mutual_fund: "Mutual fund",
  etf: "ETF",
  sgb: "SGB",
  epf: "EPF",
  ppf: "PPF",
  nps: "NPS",
  fixed_deposit: "Fixed deposit",
  custom: "Custom asset",
};

export const PRICE_SOURCE_LABELS: Record<string, string> = {
  nse_bhavcopy: "NSE Bhavcopy",
  bse_bhavcopy: "BSE Bhavcopy",
  amfi_nav: "AMFI NAV",
  protean_nps_nav: "Protean NPS NAV",
  yahoo_historical: "Yahoo Finance",
  yahoo_us: "Yahoo Finance (US)",
  manual: "Entered by hand",
};

function sentenceCase(code: string): string {
  const words = code.replace(/_/g, " ").toLowerCase().replace(/\b(sgb|rsu|nps)\b/g, (w) => w.toUpperCase());
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function accountKindLabel(kind: string): string {
  return ACCOUNT_KIND_LABELS[kind] ?? sentenceCase(kind);
}

export function instrumentKindLabel(kind: string): string {
  return INSTRUMENT_KIND_LABELS[kind] ?? sentenceCase(kind);
}

/** "SWITCH_IN" as a person would write it: "Switch in". A theme that sets labels in capitals does so itself. */
export function eventTypeLabel(eventType: string): string {
  return sentenceCase(eventType);
}
