import React from "react";
import { eventTypeLabel } from "../../lib/labels";
import { Badge, type Tone } from "../ui";
import { Activity, ArrowLeftRight, Minus, Plus } from "../ui/icons";

/** What a transaction did, as a shape: + added, − taken away, ⇄ moved, ₹ paid to you. */
type Mark = { tone: Tone; shape: React.ReactNode };

const ADDED: Mark = { tone: "gain", shape: <Plus aria-hidden /> };
const TAKEN: Mark = { tone: "loss", shape: <Minus aria-hidden /> };
const MOVED: Mark = { tone: "neutral", shape: <ArrowLeftRight aria-hidden /> };
const PAID: Mark = { tone: "highlight", shape: <span aria-hidden>₹</span> };
const OTHER: Mark = { tone: "neutral", shape: <Activity aria-hidden /> };

const MARKS: Record<string, Mark> = {
  BUY: ADDED,
  OPENING_LOT: ADDED,
  SGB_ISSUE: ADDED,
  RSU_VEST: ADDED,
  BONUS: ADDED,
  DEPOSIT: ADDED,
  CONTRIBUTION: ADDED,
  SELL: TAKEN,
  REDEMPTION: TAKEN,
  WITHDRAWAL: TAKEN,
  BUYBACK: TAKEN,
  DIVIDEND: PAID,
  DIVIDEND_REINVEST: PAID,
  INTEREST: PAID,
};

function markFor(eventType: string): Mark {
  const type = eventType.toUpperCase();
  if (type.startsWith("SWITCH") || type.startsWith("TRANSFER")) return MOVED;
  return MARKS[type] ?? OTHER;
}

/**
 * The mark for a kind of transaction. The shape and colour are for scanning a list; dividend and
 * interest share one, so always print the word (`eventTypeLabel`) beside it.
 */
export const EventMark: React.FC<{ eventType: string; size?: "sm" | "md" }> = ({ eventType, size = "md" }) => {
  const { tone, shape } = markFor(eventType);
  return (
    <Badge
      tone={tone}
      title={eventTypeLabel(eventType)}
      className={
        size === "sm"
          ? "size-5 shrink-0 justify-center !px-0"
          : "size-8 shrink-0 justify-center !px-0 text-base [&_svg]:size-4"
      }
    >
      {shape}
    </Badge>
  );
};
