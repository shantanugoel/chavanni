import { useLayoutEffect, useRef, type RefObject } from "react";

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type TrapHandler = (e: KeyboardEvent) => void;

interface TrapEntry {
  id: symbol;
  handler: TrapHandler;
  priority: number;
}

// One stack for every open trap, so only the topmost panel or dialog handles Tab and Escape.
const traps: TrapEntry[] = [];

export function hasOpenFocusTrap(): boolean {
  return traps.length > 0;
}

function onWindowKey(e: KeyboardEvent): void {
  const top = traps[traps.length - 1];
  if (top) top.handler(e);
}

function registerTrap(
  handler: TrapHandler,
  priority: number
): { unregister: () => void; isTop: () => boolean } {
  const id = Symbol("focus-trap");
  if (traps.length === 0) window.addEventListener("keydown", onWindowKey);
  const entry: TrapEntry = { id, handler, priority };
  // Higher-priority dialogs (command palette, shortcuts) stay above a panel that finishes
  // mounting later; equal priorities stack in the order they opened (latest on top).
  const at = traps.findIndex((t) => t.priority > priority);
  if (at < 0) traps.push(entry);
  else traps.splice(at, 0, entry);
  return {
    unregister: () => {
      const idx = traps.findIndex((t) => t.id === id);
      if (idx >= 0) traps.splice(idx, 1);
      if (traps.length === 0) window.removeEventListener("keydown", onWindowKey);
    },
    isTop: () => traps.length > 0 && traps[traps.length - 1].id === id,
  };
}

function focusableInside(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.hasAttribute("aria-hidden")) return false;
    if (el.tabIndex < 0) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    return el.getClientRects().length > 0 || el === document.activeElement;
  });
}

/**
 * Move focus into an open dialog/panel, keep Tab inside it, close it on Escape and return focus
 * to whatever held focus before it opened (issue #38). With `nonModal`, focus stays on the page
 * (Tab follows page order) and Escape still closes the panel; only the topmost trap handles keys.
 */
export function useFocusTrap(
  open: boolean,
  containerRef: RefObject<HTMLElement | null>,
  onClose: () => void,
  options: {
    initialFocusRef?: RefObject<HTMLElement | null>;
    nonModal?: boolean;
    priority?: number;
  } = {}
): void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const initialFocusRef = options.initialFocusRef;
  const nonModal = options.nonModal ?? false;
  const priority = options.priority ?? 0;

  useLayoutEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusFirst = () => {
      const root = containerRef.current;
      if (!root) return;
      const preferred = initialFocusRef?.current;
      if (preferred && root.contains(preferred)) {
        preferred.focus();
        return;
      }
      const items = focusableInside(root);
      (items[0] ?? root).focus();
    };
    let timer: number | undefined;
    let trap: { unregister: () => void; isTop: () => boolean } | null = null;

    const onKey = (e: KeyboardEvent) => {
      const root = containerRef.current;
      if (!root) return;
      if (e.key === "Escape") {
        if (e.defaultPrevented) return;
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (nonModal || e.key !== "Tab") return;
      const items = focusableInside(root);
      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      if (items.length === 0) {
        e.preventDefault();
        root.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const inside = active !== null && root.contains(active);
      if (e.shiftKey) {
        if (!inside || active === first) {
          e.preventDefault();
          last.focus();
        }
      } else if (!inside || active === last) {
        e.preventDefault();
        first.focus();
      }
    };
    trap = registerTrap(onKey, priority);
    if (!nonModal) {
      // Wait for the dialog/panel to commit and any caller autofocus timer to settle.
      timer = window.setTimeout(() => {
        if (trap?.isTop()) focusFirst();
      }, 0);
    }
    return () => {
      if (timer !== undefined) window.clearTimeout(timer);
      trap?.unregister();
      if (previous && previous.isConnected) {
        previous.focus({ preventScroll: true });
        // A re-render in the same commit can put focus back where it was; put it on the opener.
        queueMicrotask(() => {
          if (previous.isConnected) previous.focus({ preventScroll: true });
        });
      }
    };
  }, [open, containerRef, initialFocusRef, nonModal, priority]);
}
