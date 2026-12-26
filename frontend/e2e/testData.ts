/**
 * The browser tests' own made-up data and the figures worked out from it (not copied from the app).
 * PANs are from the repo's made-up sample allow-list.
 */

const STCG_111A_RATE_FY_2025_26 = 0.2;

export const HOLDING = {
  account: "E2E-DEMAT",
  pan: "AAAAA1111A",
  ticker: "CHVNE2E",
  name: "Chavanni E2E Holding Ltd",
  buyDate: "2025-04-10",
  initialUnits: 10,
  price: 100,
  // Unlike what was paid, so cost, value and gain can't be mistaken for each other.
  earlierPrice: 110,
  currentPrice: 120,
  addDate: "2025-07-01",
  addUnits: 5,
} as const;

export interface TaxPerson {
  account: string;
  pan: string;
  isin: string;
  ticker: string;
  name: string;
  buyDate: string;
  sellDate: string;
  units: number;
  buyPrice: number;
  sellPrice: number;
}

export const TAX_PEOPLE: readonly TaxPerson[] = [
  {
    account: "E2E-TAX-A",
    pan: "PQRST6789K",
    isin: "INE0TXA01010",
    ticker: "CHVTAXA",
    name: "Chavanni Tax A Ltd",
    buyDate: "2025-04-10",
    sellDate: "2025-06-10",
    units: 100,
    buyPrice: 100,
    sellPrice: 150,
  },
  {
    account: "E2E-TAX-B",
    pan: "ZZZZZ9999Z",
    isin: "INE0TXB01010",
    ticker: "CHVTAXB",
    name: "Chavanni Tax B Ltd",
    buyDate: "2025-04-10",
    sellDate: "2025-06-10",
    units: 100,
    buyPrice: 100,
    sellPrice: 220,
  },
];

export const UNKNOWN_TAX_PERSON = {
  account: "E2E-UNKNOWN",
  pan: "BBBBB2222B",
  ticker: "CHVUNK",
  name: "Chavanni Unknown Tax Ltd",
  transferDate: "2025-04-01",
  sellDate: "2025-06-10",
  units: 10,
  sellPrice: 100,
} as const;

export const TAX_FY = "2025-26";

export function panLabel(pan: string): string {
  return `Member ${pan.slice(-4)}`;
}

export function taxGain(person: TaxPerson): number {
  return (person.sellPrice - person.buyPrice) * person.units;
}

export function taxEstimate(person: TaxPerson): number {
  return taxGain(person) * STCG_111A_RATE_FY_2025_26;
}

export function holdingValue(units: number): number {
  return units * HOLDING.currentPrice;
}

export function holdingCost(units: number): number {
  return units * HOLDING.price;
}

export function inr(value: number, decimals = 0): string {
  return `₹${value.toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

export function unitsLabel(units: number): string {
  return units.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 3 });
}

const HEADER =
  "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees";

function row(
  account: string,
  pan: string,
  ticker: string,
  name: string,
  eventType: string,
  date: string,
  quantity: number,
  price: number,
  amount: number,
  isin = ""
): string {
  return [
    account,
    pan,
    "equity",
    isin,
    ticker,
    name,
    eventType,
    date,
    String(quantity),
    price.toFixed(2),
    amount.toFixed(2),
    "0",
  ].join(",");
}

export const SEED_CSV = [
  HEADER,
  row(
    HOLDING.account,
    HOLDING.pan,
    HOLDING.ticker,
    HOLDING.name,
    "BUY",
    HOLDING.buyDate,
    HOLDING.initialUnits,
    HOLDING.price,
    HOLDING.initialUnits * HOLDING.price
  ),
  ...TAX_PEOPLE.flatMap((person) => [
    row(
      person.account,
      person.pan,
      person.ticker,
      person.name,
      "BUY",
      person.buyDate,
      person.units,
      person.buyPrice,
      person.units * person.buyPrice,
      person.isin
    ),
    row(
      person.account,
      person.pan,
      person.ticker,
      person.name,
      "SELL",
      person.sellDate,
      person.units,
      person.sellPrice,
      person.units * person.sellPrice,
      person.isin
    ),
  ]),
  row(
    UNKNOWN_TAX_PERSON.account,
    UNKNOWN_TAX_PERSON.pan,
    UNKNOWN_TAX_PERSON.ticker,
    UNKNOWN_TAX_PERSON.name,
    "TRANSFER_IN",
    UNKNOWN_TAX_PERSON.transferDate,
    UNKNOWN_TAX_PERSON.units,
    0,
    0
  ),
  row(
    UNKNOWN_TAX_PERSON.account,
    UNKNOWN_TAX_PERSON.pan,
    UNKNOWN_TAX_PERSON.ticker,
    UNKNOWN_TAX_PERSON.name,
    "SELL",
    UNKNOWN_TAX_PERSON.sellDate,
    UNKNOWN_TAX_PERSON.units,
    UNKNOWN_TAX_PERSON.sellPrice,
    UNKNOWN_TAX_PERSON.units * UNKNOWN_TAX_PERSON.sellPrice
  ),
  "",
].join("\n");

export const ADD_BUY_CSV = [
  HEADER,
  row(
    HOLDING.account,
    HOLDING.pan,
    HOLDING.ticker,
    HOLDING.name,
    "BUY",
    HOLDING.addDate,
    HOLDING.addUnits,
    HOLDING.price,
    HOLDING.addUnits * HOLDING.price
  ),
  "",
].join("\n");

export const ONE_PAN = {
  account: "E2E-ONE-DEMAT",
  pan: "AAAAA1111A",
  isin: "INE0ONE01010",
  ticker: "CHVONE",
  name: "Chavanni One PAN Ltd",
  buyDate: "2025-04-10",
  sellDate: "2025-06-10",
  buyUnits: 10,
  sellUnits: 5,
  buyPrice: 100,
  sellPrice: 120,
  currentPrice: 120,
} as const;

export const ONE_PAN_CSV = [
  HEADER,
  row(
    ONE_PAN.account,
    ONE_PAN.pan,
    ONE_PAN.ticker,
    ONE_PAN.name,
    "BUY",
    ONE_PAN.buyDate,
    ONE_PAN.buyUnits,
    ONE_PAN.buyPrice,
    ONE_PAN.buyUnits * ONE_PAN.buyPrice,
    ONE_PAN.isin
  ),
  row(
    ONE_PAN.account,
    ONE_PAN.pan,
    ONE_PAN.ticker,
    ONE_PAN.name,
    "SELL",
    ONE_PAN.sellDate,
    ONE_PAN.sellUnits,
    ONE_PAN.sellPrice,
    ONE_PAN.sellUnits * ONE_PAN.sellPrice,
    ONE_PAN.isin
  ),
  "",
].join("\n");

export const EDGE_HOLDINGS = [
  {
    account: "E2E-VERY-LONG-ACCOUNT-NAME-ALPHA",
    pan: "QQQQQ1111Q",
    ticker: "EDGELONG",
    isin: "INE0EDG01001",
    name: "Shri Chavanni Very Long Mutual Fund Scheme Name That Wraps Across Several Lines Direct Growth Plan",
    buyDate: "2024-05-10",
    units: 1000,
    buyPrice: 250000,
    currentPrice: 40,
    earlierPrice: 45,
  },
  {
    account: "E2E-EDGE-BETA",
    pan: "QQQQQ1111Q",
    ticker: "EDGEBIG",
    isin: "INE0EDG01002",
    name: "Chavanni Edge Huge Gain Holding Ltd",
    buyDate: "2024-06-10",
    units: 50,
    buyPrice: 100,
    currentPrice: 500000,
    earlierPrice: 450000,
  },
] as const;

export const EDGE_CSV = [
  HEADER,
  ...EDGE_HOLDINGS.map((h) =>
    row(
      h.account,
      h.pan,
      h.ticker,
      h.name,
      "BUY",
      h.buyDate,
      h.units,
      h.buyPrice,
      h.units * h.buyPrice
    )
  ),
  "",
].join("\n");

/** A file that asks for a new account's PAN and conflicts with the seeded E2E holding's buy. */
export const PAN_AND_CONFLICT_CSV = [
  HEADER,
  row(
    HOLDING.account,
    HOLDING.pan,
    HOLDING.ticker,
    HOLDING.name,
    "BUY",
    HOLDING.buyDate,
    HOLDING.initialUnits,
    HOLDING.price + 1,
    HOLDING.initialUnits * (HOLDING.price + 1)
  ),
  row(
    "E2E-KEY-NEW",
    "QQQQQ1111Q",
    HOLDING.ticker,
    HOLDING.name,
    "BUY",
    "2025-08-01",
    5,
    50,
    250
  ),
  "",
].join("\n");
