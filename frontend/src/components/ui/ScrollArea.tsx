import React from "react";
import { cx } from "./cx";

export interface ScrollAreaProps extends React.ComponentProps<"div"> {
  /** Names the area for screen readers: what is inside, such as "Recent activity table". */
  label: string;
  /** `card` stands alone on a page, `box` sits inside a card, `none` has no frame. */
  frame?: "card" | "box" | "none";
}

const FRAMES = { card: "cv-card", box: "rounded-md border border-rule", none: "" };

/**
 * A box whose content may be wider than the screen. It can be reached and scrolled by keyboard, and
 * its right edge fades while there is more to see.
 */
export const ScrollArea: React.FC<ScrollAreaProps> = ({
  label,
  frame = "box",
  className,
  ...rest
}) => (
  <div
    role="region"
    aria-label={label}
    tabIndex={0}
    className={cx("cv-scroll-x overflow-x-auto", FRAMES[frame], className)}
    {...rest}
  />
);
