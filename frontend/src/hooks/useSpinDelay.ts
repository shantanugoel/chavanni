import { useEffect, useState } from "react";

/**
 * A busy flag that waits before showing and then stays a minimum time, so a quick reply never
 * flashes a spinner and a slow one does not flicker off and on.
 */
export function useSpinDelay(busy: boolean, delay = 200, minDuration = 500): boolean {
  const [shown, setShown] = useState(false);
  const [shownAt, setShownAt] = useState(0);
  useEffect(() => {
    if (busy && !shown) {
      const t = window.setTimeout(() => {
        setShown(true);
        setShownAt(Date.now());
      }, delay);
      return () => window.clearTimeout(t);
    }
    if (!busy && shown) {
      const t = window.setTimeout(() => setShown(false), Math.max(0, minDuration - (Date.now() - shownAt)));
      return () => window.clearTimeout(t);
    }
    return undefined;
  }, [busy, shown, shownAt, delay, minDuration]);
  return shown;
}
