import { Tooltip } from "@base-ui/react/tooltip";
import React from "react";
import { markTips } from "./tips";

/** The one tooltip every icon opens. The app mounts it once. */
export const MarkTips: React.FC = () => (
  <Tooltip.Root handle={markTips}>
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
