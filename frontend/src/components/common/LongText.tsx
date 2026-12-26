import React, { useState } from "react";
import { Button } from "../ui";

// Longer than this fills a phone screen, as a list of 15 or more vests to correct does.
const LONG = 420;

/** Text that starts shortened when it is long, with the whole of it one press away. */
export const LongText: React.FC<{ text: string; className?: string }> = ({ text, className }) => {
  const [open, setOpen] = useState(false);
  if (text.length <= LONG) return <p className={className}>{text}</p>;
  return (
    <div className="space-y-1">
      <p className={`${className ?? ""}${open ? "" : " line-clamp-3"}`}>{text}</p>
      <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Show less" : "Show all"}
      </Button>
    </div>
  );
};
