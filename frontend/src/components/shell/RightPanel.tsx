import { X } from "lucide-react";
import React, { useEffect, useRef, useState } from "react";
import { useFocusTrap } from "../../hooks/useFocusTrap";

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
      {/* Translucent click-outside backdrop in overlay mode (<1440px) */}
      <div
        aria-hidden="true"
        onClick={onClose}
        className="fixed inset-0 top-[52px] z-20 bg-black/25 min-[1440px]:hidden"
      />
      <aside
        ref={panelRef}
        aria-label={title}
        tabIndex={-1}
        className="cv-panel-slide fixed top-[52px] bottom-0 right-0 z-30 w-full sm:w-[448px] min-[1440px]:sticky min-[1440px]:top-[52px] min-[1440px]:h-[calc(100vh-52px)] min-[1440px]:z-auto min-[1440px]:shrink-0 bg-[var(--cv-surface-raised)] border-l border-[var(--cv-rule-strong)] shadow-[var(--cv-shadow-raised)] flex flex-col outline-none"
      >
        <div className="flex items-start justify-between gap-3 px-4 py-3.5 border-b border-[var(--cv-rule)] bg-[var(--cv-surface)]/50 shrink-0">
          <div className="min-w-0">
            <h2 className="text-[15px] font-semibold leading-snug text-[var(--cv-ink)] truncate">
              {title}
            </h2>
            {subtitle && (
              <p className="text-[11px] font-mono-code text-[var(--cv-ink-muted)] mt-0.5 truncate">
                {subtitle}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <kbd className="cv-kbd hidden sm:inline-flex">Esc</kbd>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close panel"
              className="p-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:border-[var(--cv-rule-strong)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>
        <div className="flex-1 overflow-y-auto p-4">{children}</div>
      </aside>
    </>
  );
};
