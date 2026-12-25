import React from "react";
import { eventTypeLabel } from "../../lib/labels";
import { eventKind, isEverydayEvent } from "./marks/kinds";
import { Mark } from "./marks/Mark";
import { eventTip } from "./marks/tips";

/**
 * What a transaction did. The everyday four stand in for their word, which shows on pointing. For any
 * other kind, print the word beside it (`isEverydayEvent`).
 */
export const EventMark: React.FC<{ eventType: string }> = ({ eventType }) => {
  return <Mark name={eventKind(eventType)} label={isEverydayEvent(eventType) ? eventTypeLabel(eventType) : undefined} tip={eventTip(eventType)} row />;
};
