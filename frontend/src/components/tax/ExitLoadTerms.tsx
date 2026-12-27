import { useId, useLayoutEffect, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { Button, cx } from "../ui";

type HarvestExitLoadDto = components["schemas"]["HarvestExitLoadDto"];

/**
 * A fund's published exit-load terms, or why there are none. The text comes from an outside file,
 * so it is only ever rendered as text.
 */
export function ExitLoadTerms({ terms }: { terms: HarvestExitLoadDto }) {
  const id = useId();
  const textRef = useRef<HTMLParagraphElement>(null);
  const [open, setOpen] = useState(false);
  const [clipped, setClipped] = useState(false);

  // Measured, as how much fits in three lines depends on the width and the theme's type.
  useLayoutEffect(() => {
    const el = textRef.current;
    if (!el || open) return;
    const measure = () => setClipped(el.scrollHeight > el.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [open, terms.text]);

  return (
    <div className="space-y-1 border-t border-rule pt-2 text-sm leading-snug" data-testid="exit-load">
      <div className="text-xs text-ink-muted">Exit load terms</div>
      {terms.text ? (
        <p
          id={id}
          ref={textRef}
          className={cx("whitespace-pre-wrap break-words", !open && "line-clamp-3")}
        >
          {terms.text}
        </p>
      ) : (
        <div>—</div>
      )}
      {terms.text && clipped && (
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
        >
          {open ? "Show less" : "Show full terms"}
        </Button>
      )}
      <p className="text-xs text-ink-muted">
        {terms.note} Source:{" "}
        <a href={terms.source_url} target="_blank" rel="noreferrer" className="text-accent underline">
          {terms.source}
        </a>
      </p>
    </div>
  );
}
