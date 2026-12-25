import { Tooltip } from "@base-ui/react/tooltip";
import React, { useId, useRef } from "react";
import { quickTip, type QuickTipContent } from "./tipHandle";

/** A tapped tip has no pointer to leave it, so it closes when the page moves. One function, so taps don't add up. */
const closeOnScroll = () => quickTip.close();

/** The one tooltip all of them open. The app mounts it once. */
export const QuickTipHost: React.FC = () => (
  <Tooltip.Root handle={quickTip}>
    {({ payload }) => (
      <Tooltip.Portal>
        <Tooltip.Positioner side="top" align="start" sideOffset={6} collisionPadding={12} className="z-(--z-tooltip)">
          <Tooltip.Popup className="max-w-60 rounded-item bg-ink px-2.5 py-1.5 text-xs text-surface shadow-raised origin-(--transform-origin) motion-pop data-starting-style:scale-95 data-starting-style:opacity-0 data-ending-style:opacity-0 data-instant:transition-none motion-reduce:transition-none">
            {payload?.label && <span className="block font-semibold">{payload.label}</span>}
            {payload?.text}
          </Tooltip.Popup>
        </Tooltip.Positioner>
      </Tooltip.Portal>
    )}
  </Tooltip.Root>
);

/**
 * Something that says more when pointed at. A finger can't hover, so a tap opens it too: always
 * (`explain`), only where the tap has nothing else to do (`spare`), or never (`none`).
 */
export const QuickTip: React.FC<
  QuickTipContent & { tap: "explain" | "spare" | "none"; render: React.ReactElement; children: React.ReactNode }
> = ({ label, text, tap, render, children }) => {
  const id = useId();
  const byTouch = useRef(false);
  const wasOpen = useRef(false);
  return (
    <Tooltip.Trigger
      id={id}
      handle={quickTip}
      payload={{ label, text }}
      delay={250}
      onPointerDownCapture={(e) => {
        byTouch.current = e.pointerType !== "mouse";
        // Read before Base UI closes it: a second tap on the same thing puts it away.
        wasOpen.current = e.currentTarget.hasAttribute("data-popup-open");
      }}
      onClick={(e) => {
        const touched = byTouch.current;
        byTouch.current = false;
        // Something around this, such as a row that opens its holding, already uses the tap.
        const taken = tap === "spare" && e.currentTarget.closest("button, a, summary, .cursor-pointer");
        // Base UI closes the tip on any click, and one that is about to open, so it can't cover a new panel.
        if (!touched || tap === "none" || taken) return;
        e.preventDefault();
        e.stopPropagation();
        if (wasOpen.current) return;
        // After that close, open it for the finger.
        window.setTimeout(() => quickTip.open(id));
        window.addEventListener("scroll", closeOnScroll, { once: true, capture: true, passive: true });
      }}
      render={render}
    >
      {children}
    </Tooltip.Trigger>
  );
};
