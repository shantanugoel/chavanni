import React from "react";
import { ChevronDown } from "../ui/icons";

/** What nearly every fund name ends with. Anything else, such as a Regular plan or IDCW, stays on screen. */
const USUAL_PLAN = /^(.+\S)(\s+-\s+Direct(?:\s+Plan)?(?:\s+-)?\s+Growth)$/i;

/** An instrument's name. Phones hide the usual plan ending from view, not from screen readers. */
export const InstrumentName: React.FC<{ name: string }> = ({ name }) => {
  const m = USUAL_PLAN.exec(name);
  return (
    <span className="font-semibold">
      {m ? m[1] : name}
      {m && <span className="max-md:sr-only">{m[2]}</span>}
    </span>
  );
};

/**
 * One item in a list: its name and its figure, then one quiet line about both. Only something the
 * person has to act on goes below that, as children. The rest belongs behind a tap.
 */
export const TwoLineRow: React.FC<{
  mark?: React.ReactNode;
  title: React.ReactNode;
  value: React.ReactNode;
  note?: React.ReactNode;
  subvalue?: React.ReactNode;
  children?: React.ReactNode;
}> = ({ mark, title, value, note, subvalue, children }) => (
  <div className="flex items-center gap-3">
    {mark}
    <div className="min-w-0 flex-1">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 break-words text-ink">{title}</div>
        <div className="shrink-0 text-right font-semibold tabular-nums text-ink">{value}</div>
      </div>
      {(note || subvalue) && (
        // Two long figures wrap instead of running past the edge.
        <div className="mt-0.5 flex flex-wrap items-baseline justify-between gap-x-3 text-xs font-normal text-ink-muted">
          <div className="min-w-0">{note}</div>
          <div className="ml-auto text-right tabular-nums">{subvalue}</div>
        </div>
      )}
      {children}
    </div>
  </div>
);

/** A row that opens for the rest of what is known. The heading is drawn as given, with a mark that it opens. */
export const OpensUp: React.FC<{ summary: React.ReactNode; children: React.ReactNode }> = ({
  summary,
  children,
}) => (
  <details>
    <summary className="flex cursor-pointer list-none items-center gap-2 [&::-webkit-details-marker]:hidden">
      <div className="min-w-0 flex-1">{summary}</div>
      <ChevronDown
        aria-hidden
        className="size-3.5 shrink-0 text-ink-muted motion-slide motion-reduce:transition-none [details[open]>summary>&]:rotate-180"
      />
    </summary>
    {children}
  </details>
);
