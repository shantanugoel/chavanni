import React, { useEffect, useRef, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";
import { IconButton } from "../ui/IconButton";
import { CloseIcon } from "../ui/icons";

const NON_MODAL_QUERY = "(min-width: 1500px)";

function useNonModalWidth(): boolean {
  const [matches, setMatches] = useState(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
    return window.matchMedia(NON_MODAL_QUERY).matches;
  });
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(NON_MODAL_QUERY);
    const update = () => setMatches(mq.matches);
    update();
    mq.addEventListener?.("change", update);
    return () => mq.removeEventListener?.("change", update);
  }, []);
  return matches;
}

export interface RightPanelProps {
  open: boolean;
  title: string;
  subtitle?: string;
  onClose: () => void;
  returnFocusKey?: unknown;
  children: React.ReactNode;
}

export const RightPanel: React.FC<RightPanelProps> = ({
  open,
  title,
  subtitle,
  onClose,
  returnFocusKey,
  children,
}) => {
  const panelRef = useRef<HTMLElement | null>(null);
  const nonModal = useNonModalWidth();
  useFocusTrap(open, panelRef, onClose, { nonModal, returnFocusKey });

  if (!open) return null;

  return (
    <>
      {/* Click-outside backdrop while the panel covers the page (<1440px) */}
      <div
        aria-hidden="true"
        onClick={onClose}
        className="fixed inset-0 top-header z-nav bg-scrim min-[1440px]:hidden"
      />
      <aside
        ref={panelRef}
        aria-label={title}
        tabIndex={-1}
        className="cv-panel-slide fixed bottom-0 right-0 top-header z-header flex w-full flex-col border-l border-rule bg-surface-raised shadow-raised outline-hidden sm:w-[460px] min-[1440px]:sticky min-[1440px]:top-header min-[1440px]:z-auto min-[1440px]:mr-2 min-[1440px]:h-[calc(100dvh-var(--spacing-header)-8px)] min-[1440px]:shrink-0 min-[1440px]:rounded-xl min-[1440px]:border min-[1440px]:shadow-none"
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-rule px-4 py-3.5">
          <div className="min-w-0">
            <h2 className="truncate text-lg font-medium text-ink" title={title}>
              {title}
            </h2>
            {subtitle && (
              <p className="text-2xs font-mono text-ink-muted mt-0.5 truncate">
                {subtitle}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <kbd className="cv-kbd hidden sm:inline-flex">Esc</kbd>
            <IconButton
              onClick={onClose}
              aria-label="Close panel"
              appearance="outline"
              size="sm"
            >
              <CloseIcon className="w-4 h-4" />
            </IconButton>
          </div>
        </div>
        <div className="cv-scroll-y flex-1 p-4 pb-[calc(1rem+env(safe-area-inset-bottom,0px))]">{children}</div>
      </aside>
    </>
  );
};
