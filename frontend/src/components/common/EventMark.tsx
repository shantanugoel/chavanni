import React from "react";
import { Activity, ArrowLeftRight, Minus, Plus, ShoppingBag, Tag } from "../ui/icons";

/** What a transaction did, as a shape: a bag bought, a price tag sold, ₹ paid to you, ⇄ moved, + and − the rest. */
type Mark = { tone: keyof typeof TONES; shape: React.ReactNode };

const BOUGHT: Mark = { tone: "gain", shape: <ShoppingBag /> };
const SOLD: Mark = { tone: "loss", shape: <Tag /> };
const ADDED: Mark = { tone: "gain", shape: <Plus /> };
const TAKEN: Mark = { tone: "loss", shape: <Minus /> };
const MOVED: Mark = { tone: "neutral", shape: <ArrowLeftRight /> };
const PAID: Mark = { tone: "highlight", shape: "₹" };
const OTHER: Mark = { tone: "neutral", shape: <Activity /> };

const MARKS: Record<string, Mark> = {
  BUY: BOUGHT,
  OPENING_LOT: ADDED,
  SGB_ISSUE: ADDED,
  RSU_VEST: ADDED,
  BONUS: ADDED,
  DEPOSIT: ADDED,
  CONTRIBUTION: ADDED,
  SELL: SOLD,
  REDEMPTION: SOLD,
  WITHDRAWAL: TAKEN,
  BUYBACK: SOLD,
  DIVIDEND: PAID,
  DIVIDEND_REINVEST: PAID,
  INTEREST: PAID,
};

function markFor(eventType: string): Mark {
  const type = eventType.toUpperCase();
  if (type.startsWith("SWITCH") || type.startsWith("TRANSFER")) return MOVED;
  return MARKS[type] ?? OTHER;
}

const TONES = {
  gain: "bg-gain-soft text-gain",
  loss: "bg-loss-soft text-loss",
  highlight: "bg-highlight-soft text-highlight",
  neutral: "bg-surface-sunken text-ink-muted",
};

/**
 * The mark for a kind of transaction. The shape and colour are for scanning a list; dividend and
 * interest share one, so always print the word (`eventTypeLabel`) beside it.
 */
export const EventMark: React.FC<{ eventType: string }> = ({ eventType }) => {
  const { tone, shape } = markFor(eventType);
  return (
    <span
      aria-hidden
      className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full font-semibold [&_svg]:size-4 ${TONES[tone]}`}
    >
      {shape}
    </span>
  );
};
