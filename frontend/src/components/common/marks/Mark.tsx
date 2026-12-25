import React, { useEffect, useRef, useState } from "react";
import { QuickTip } from "../QuickTip";
import { GLYPHS, type GlyphName } from "./glyphs";
import "./marks.css";
import { TIPS } from "./tips";

/**
 * An icon that stands for a repeated word. Pointing at it, or tapping it, says what it means. With
 * `label` it is the word, and a screen reader says it. Without, the word is printed beside it and the
 * icon is silent.
 * It acts out its meaning when what it says has just changed, such as a feed going from old to fresh,
 * and when it, or a row with the class `mk-play`, is pointed at or focused.
 */
export const Mark: React.FC<{
  name: GlyphName;
  label?: string;
  /** One line for the tooltip, when more is known than what the icon means in general. */
  tip?: string;
  /** Full size, for the start of a list row. Otherwise it follows the size of the text. */
  row?: boolean;
  /** No gold, and the colour of the words around it: for small print. */
  plain?: boolean;
  className?: string;
}> = ({ name, label, tip, row = false, plain = false, className = "" }) => {
  const shown = useRef(name);
  const [changed, setChanged] = useState(false);
  useEffect(() => {
    if (shown.current === name) return;
    shown.current = name;
    setChanged(true);
  }, [name]);
  useEffect(() => {
    if (!changed) return;
    const timer = window.setTimeout(() => setChanged(false), 1100);
    return () => window.clearTimeout(timer);
  }, [changed, name]);
  return (
    <QuickTip
      label={label}
      text={tip ?? TIPS[name]}
      tap={plain ? "none" : "explain"}
      render={
        <span
          data-play={changed ? "" : undefined}
          aria-hidden={label ? undefined : true}
          className={`mk-play relative inline-flex shrink-0 items-center justify-center ${
            row ? "size-8" : "size-[1.3em] align-[-0.3em]"
          } ${plain ? "mk-plain" : ""} ${className}`}
        />
      }
    >
      <svg className={`mk ${row ? "size-[26px]" : "size-full"}`} viewBox="0 0 24 24" aria-hidden>
        {GLYPHS[name]}
      </svg>
      {label && <span className="sr-only">{tip ? `${label}. ${tip}` : label}</span>}
    </QuickTip>
  );
};
