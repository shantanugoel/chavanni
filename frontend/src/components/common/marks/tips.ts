import { Tooltip } from "@base-ui/react/tooltip";
import type { GlyphName } from "./glyphs";

export interface MarkTip {
  /** The word the icon stands for. Left out where the word is printed beside it. */
  label?: string;
  text: string;
}

/** Every icon opens the same tooltip (MarkTips), so a long ledger has one popup and not hundreds. */
export const markTips = Tooltip.createHandle<MarkTip>();

/** What each icon means, in one line. A caller that knows more, such as a limit in days, says that. */
export const TIPS: Record<GlyphName, string> = {
  buy: "You paid for these units, and they were added to what you own.",
  sell: "You gave up these units for money. Any gain or loss is under Tax.",
  dividend: "A payout from the company or fund. Your units stay the same.",
  interest: "Earned just for holding this, without selling anything.",
  putIn: "Money added to this account.",
  takenOut: "Money taken out of this account.",
  opening: "What you already owned when your records here begin.",
  moved: "Moved from one place to another.",
  bonus: "Extra shares from the company, at no cost to you.",
  split: "Each share was divided into more shares of a lower value.",
  merged: "The company joined another, and your shares were exchanged.",
  valued: "A new value was noted. No money moved.",
  other: "Something else that changed this holding.",

  fund: "Many people's money in one pot. Priced once a day.",
  share: "Part of one company. Priced on the stock exchange.",
  etf: "A fund you buy and sell on the exchange, like a share.",
  gold: "Its value follows the price of gold.",
  pension: "Provident fund savings that earn interest every year.",
  deposit: "Money kept with a bank for a fixed time, at a fixed rate.",
  liquid: "Lends money for interest. Usually steadier than shares.",
  retirement: "Pension savings, mostly locked until you retire.",
  property: "A home or land, at the value you entered.",
  asset: "Something else you own, at the value you entered.",

  statement: "Read from a file you imported.",
  byHand: "Not read from a statement.",
  broker: "Read from the trade file your broker gives you.",
  app: "Sent by a connected app.",
  email: "Picked up from your email.",

  good: "Nothing to do here.",
  due: "Older than it should be.",
  problem: "Something went wrong.",
  unknown: "Not known yet.",
  locked: "This money can't be taken out yet.",
};

/** Types that share an icon but not a meaning. */
const EVENT_TIPS: Record<string, string> = {
  SGB_ISSUE: "New gold bonds, bought when they were issued.",
  RSU_VEST: "Shares from your employer became yours.",
  REDEMPTION: "These units were paid back to you in money.",
  BUYBACK: "The company bought these shares back from you.",
  DIVIDEND_REINVEST: "The payout bought more units instead of reaching your bank.",
  DEMERGER: "Part of the company became a separate one, and you got shares in it.",
};

export function eventTip(eventType: string): string | undefined {
  const type = eventType.toUpperCase();
  if (type.startsWith("SWITCH")) return "Moved from one fund to another.";
  if (type.startsWith("TRANSFER")) return "Moved between accounts. Nothing was bought or sold.";
  return EVENT_TIPS[type];
}
