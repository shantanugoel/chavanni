import { HelpCircle } from "lucide-react";
import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { getTopFocusTrapRoot } from "../../hooks/useFocusTrap";

export const GLOSSARY = {
  TWR: {
    term: "TWR (Time-Weighted Return)",
    explanation:
      "Measures pure investment performance by stripping out the timing and size of your deposits and withdrawals — ideal for comparing directly against Nifty 50 TRI.",
  },
  XIRR: {
    term: "XIRR (Extended Internal Rate of Return)",
    explanation:
      "Your money-weighted annualized return, accounting for the exact dates and amounts of every SIP, purchase, dividend, and redemption.",
  },
  SEC_112A: {
    term: "Equity LTCG (s.112A / s.198)",
    explanation:
      "Long-term capital gains on Indian equities and equity mutual funds. The rate and yearly exemption depend on the selected financial year and follow the dated tax rule table.",
  },
  SEC_111A: {
    term: "Equity STCG (s.111A / s.196)",
    explanation:
      "Short-term capital gains on listed Indian equities and equity-oriented mutual funds. The rate depends on the transfer date and selected financial year and follows the dated tax rule table.",
  },
  SEC_50AA: {
    term: "Specified funds (s.50AA / s.76)",
    explanation:
      "Gains on specified mutual funds and other debt assets follow the dated tax rule table for the selected financial year. Specified funds acquired on or after the cutoff are treated as short-term and taxed at your slab rate.",
  },
  GRANDFATHERING: {
    term: "31 Jan 2018 Grandfathering",
    explanation:
      "For equity shares and equity MFs bought before 1 Feb 2018, the cost of acquisition is stepped up to the Fair Market Value on 31 Jan 2018 (capped at sale price). It is not applied to shares split after 31 Jan 2018, at a gain or a loss (not verified).",
  },
  EFFECTIVE_STOCKS: {
    term: "Effective Stocks (1 / Σw²)",
    explanation:
      "Inverse Herfindahl index of your true look-through equity portfolio. Even if you own 80 stocks, if 5 stocks hold 80% of your money, effective stocks may only be ~7–10. Higher means better diversification.",
  },
  SEBI_OVERLAP: {
    term: "SEBI Feb-2026 Pairwise Overlap",
    explanation:
      "Computed as Σ min(wA, wB) across common underlying equity stocks between two mutual fund schemes, excluding hedged equity / arbitrage positions. Above 40% signals redundant holdings.",
  },
  INTRADAY_SPECULATIVE: {
    term: "Speculative / intraday (not verified)",
    explanation:
      "Same-day buys and sells of the same share or ETF in one account are treated as speculative business income, not capital gains (1961 Act s.43(5), s.73; 2025 Act s.66(31), s.113). Matching same-day trades before FIFO is not prescribed by any Act, Rule or circular, so it is not verified. Speculation income is taxed at slab rates and is not included in the capital-gains estimate; a speculation loss can be set off only against speculation profit, so it never reduces capital gains.",
  },
  IFOS: {
    term: "Income from Other Sources",
    explanation:
      "Dividends, SGB semi-annual interest, and taxable EPF interest (> ₹2.5 L/yr employee contribution) are taxed at your normal income tax slab under Income from Other Sources. Dividends from Indian companies and funds received before 1 April 2020 follow the rules shown for that year.",
  },
} as const;

export type GlossaryKey = keyof typeof GLOSSARY;

export interface InfoTipProps {
  term?: GlossaryKey;
  label?: string;
  explanation?: string;
  /** Optional link to the screen that fixes the issue being explained. */
  linkPath?: string | null;
  linkLabel?: string | null;
  /** Accessible name for the trigger button (for example "Explain Net worth: Incomplete"). */
  ariaLabel?: string;
  /** Move inside the app without a reload (keeps PAN scope and privacy mode). */
  onNavigate?: (path: string) => void;
  children?: React.ReactNode;
}

const EDGE_GAP = 8;

const FOCUSABLE_SELECTOR =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

/** The next focusable control after `trigger` in page order, never anything inside `tip`. */
function focusAfter(trigger: HTMLButtonElement, tip: HTMLElement | null): void {
  // Inside a modal panel the popover is a portal outside the trap, so stay within the panel and
  // wrap there instead of handing focus to an element the trap would reject.
  const trapRoot = getTopFocusTrapRoot();
  const scope: ParentNode = trapRoot && trapRoot.contains(trigger) ? trapRoot : document;
  const candidates = Array.from(scope.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => {
      if (tip?.contains(el)) return false;
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      return (
        el.tabIndex >= 0 &&
        rect.width > 0 &&
        rect.height > 0 &&
        style.display !== "none" &&
        style.visibility !== "hidden"
      );
    }
  );
  const index = candidates.indexOf(trigger);
  if (index < 0) {
    (document.activeElement as HTMLElement | null)?.blur();
    return;
  }
  const next = candidates[index + 1] ?? candidates[0];
  if (next) next.focus();
  else (document.activeElement as HTMLElement | null)?.blur();
}

// Only one explanation popover is open at a time (tabbing to one and hovering another must not
// show both). Each open popover registers how to close itself here.
const openInfoTips = new Map<string, () => void>();

/**
 * Accessible hover, focus and tap popover explaining Indian finance & tax terminology.
 *
 * The popover is drawn on the page body and kept inside the window, so a scrolling table, a narrow
 * screen or a short window never cuts it off. It closes on Escape, on a press elsewhere, on a
 * second tap, and when its button scrolls out of sight.
 */
export const InfoTip: React.FC<InfoTipProps> = ({
  term,
  label,
  explanation,
  linkPath = null,
  linkLabel = null,
  ariaLabel,
  onNavigate,
  children,
}) => {
  const [open, setOpen] = useState(false);
  const [bodyScrolls, setBodyScrolls] = useState(false);
  const wrapperRef = useRef<HTMLSpanElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const tipRef = useRef<HTMLSpanElement>(null);
  const linkRef = useRef<HTMLAnchorElement>(null);
  const hideTimerRef = useRef<number | null>(null);
  // Set when a tap starts on an open popover's button: focus and click follow the same tap, so the
  // click alone can't tell an opening tap from a closing one.
  const closingTapRef = useRef(false);
  // Set before focus returns to the trigger after Escape; the focus handler must not reopen it.
  const skipFocusOpenRef = useRef(false);
  const cancelHide = () => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  };
  const scheduleHide = () => {
    cancelHide();
    // A small delay lets a mouse user cross the gap from the badge to the fix link in the popup.
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      setOpen(false);
    }, 150);
  };
  useEffect(() => cancelHide, []);
  const tipId = useId();

  useEffect(() => {
    if (!open) return;
    for (const [id, close] of openInfoTips) {
      if (id !== tipId) close();
    }
    openInfoTips.set(tipId, () => setOpen(false));
    return () => {
      openInfoTips.delete(tipId);
    };
  }, [open, tipId]);

  const entry = term ? GLOSSARY[term] : undefined;
  const title = label || entry?.term || "";
  const body = explanation || entry?.explanation || "";

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const tip = tipRef.current;
      const button = buttonRef.current;
      if (!tip || !button) return;
      const { clientWidth, clientHeight } = document.documentElement;
      tip.style.maxHeight = `${clientHeight - 2 * EDGE_GAP}px`;
      // A popover taller than the window needs the pointer to scroll its text; one with a fix link
      // needs it so the link is clickable/tappable by mouse, keyboard and touch.
      const bodyEl = tip.querySelector<HTMLElement>("[data-infotip-body]");
      const scrolls = !!bodyEl && (bodyEl.scrollHeight > bodyEl.clientHeight || bodyEl.scrollWidth > bodyEl.clientWidth);
      setBodyScrolls(scrolls);
      tip.style.pointerEvents = linkPath || scrolls || tip.scrollHeight > tip.clientHeight ? "auto" : "none";
      const anchor = button.getBoundingClientRect();
      const { width, height } = tip.getBoundingClientRect();
      const left = anchor.left + anchor.width / 2 - width / 2;
      const above = anchor.top - height - EDGE_GAP;
      const top = above >= EDGE_GAP ? above : anchor.bottom + EDGE_GAP;
      const maxLeft = clientWidth - width - EDGE_GAP;
      const maxTop = clientHeight - height - EDGE_GAP;
      tip.style.left = `${Math.max(EDGE_GAP, Math.min(left, maxLeft))}px`;
      tip.style.top = `${Math.max(EDGE_GAP, Math.min(top, maxTop))}px`;
    };
    const follow = () => {
      const button = buttonRef.current;
      if (!button) return;
      const { left, top, width, height } = button.getBoundingClientRect();
      const cx = left + width / 2;
      const cy = top + height / 2;
      if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) {
        setOpen(false);
        return;
      }
      // Ignore the popover itself when checking what covers the button: when a tiny window makes
      // the popover cover its own button it may stay open, but a sticky/fixed bar between them
      // means the button has scrolled out of sight and the popover must close.
      const shown = document
        .elementsFromPoint(cx, cy)
        .find((el) => !tipRef.current?.contains(el));
      if (shown && button.contains(shown)) place();
      else setOpen(false);
    };
    place();
    window.addEventListener("scroll", follow, true);
    window.addEventListener("resize", follow);
    return () => {
      window.removeEventListener("scroll", follow, true);
      window.removeEventListener("resize", follow);
    };
  }, [open, title, body, linkPath, linkLabel]);

  useEffect(() => {
    if (!open) return;
    // Capture on the window runs before the drawer's own Escape handler, so one press closes only
    // the popover.
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      const wasInLink = !!tipRef.current?.contains(document.activeElement);
      if (wasInLink) skipFocusOpenRef.current = true;
      setOpen(false);
      if (wasInLink) buttonRef.current?.focus();
    };
    // Safari doesn't focus a tapped button, so blur alone can't close the popover there.
    const onPress = (e: PointerEvent) => {
      const own = e.pointerType === "mouse" ? wrapperRef.current : buttonRef.current;
      const target = e.target as Node;
      if (!own?.contains(target) && !tipRef.current?.contains(target)) setOpen(false);
    };
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("pointerdown", onPress, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("pointerdown", onPress, true);
    };
  }, [open]);

  return (
    <span
      ref={wrapperRef}
      className="relative inline-flex items-center gap-1 align-middle"
      onPointerEnter={(e) => {
        if (e.pointerType === "mouse") {
          cancelHide();
          setOpen(true);
        }
      }}
      onPointerLeave={(e) => {
        if (e.pointerType === "mouse") scheduleHide();
      }}
    >
      {children}
      <button
        ref={buttonRef}
        type="button"
        aria-label={ariaLabel || (title ? `Explain ${title}` : "More information")}
        aria-describedby={open ? tipId : undefined}
        onFocus={() => {
          if (skipFocusOpenRef.current) {
            skipFocusOpenRef.current = false;
            return;
          }
          cancelHide();
          setOpen(true);
        }}
        onBlur={(e) => {
          if (e.relatedTarget && tipRef.current?.contains(e.relatedTarget as Node)) return;
          scheduleHide();
        }}
        onKeyDown={(e) => {
          if (e.key !== "Tab" || e.shiftKey || !open) return;
          if (linkPath && linkRef.current) {
            e.preventDefault();
            linkRef.current.focus();
          } else if (bodyScrolls) {
            const bodyEl = tipRef.current?.querySelector<HTMLElement>("[data-infotip-body]");
            if (bodyEl) {
              e.preventDefault();
              bodyEl.focus();
            }
          }
        }}
        onPointerDown={(e) => {
          closingTapRef.current = open && e.pointerType !== "mouse";
        }}
        onClick={(e) => {
          e.stopPropagation();
          cancelHide();
          setOpen(!closingTapRef.current);
          closingTapRef.current = false;
        }}
        className="inline-flex items-center justify-center text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)] rounded-full p-0.5 transition-colors"
      >
        <HelpCircle className="w-3.5 h-3.5" />
      </button>
      {open &&
        createPortal(
          <span
            ref={tipRef}
            id={tipId}
            role="tooltip"
            onMouseDown={(e) => e.preventDefault()}
            onPointerEnter={(e) => {
              if (e.pointerType === "mouse") cancelHide();
            }}
            onPointerLeave={(e) => {
              if (e.pointerType === "mouse") scheduleHide();
            }}
            onClick={(e) => {
              // A popover this tall covers its own button, so the second tap lands here. A click
              // on the text's own scrollbar must not close it.
              e.stopPropagation();
              const target = e.target as HTMLElement;
              if (target.closest("a")) return;
              const outer = e.currentTarget.getBoundingClientRect();
              const inOuterScrollbar =
                e.clientX >= outer.left + e.currentTarget.clientWidth ||
                e.clientY >= outer.top + e.currentTarget.clientHeight;
              const scroller = tipRef.current?.querySelector<HTMLElement>("[data-infotip-body]") ?? null;
              let inInnerScrollbar = false;
              if (scroller) {
                const rect = scroller.getBoundingClientRect();
                // Overlay scrollbars take no layout width, so treat the outer strip as the bar.
                const nearRight = e.clientX >= rect.right - 18;
                const nearBottom = e.clientY >= rect.bottom - 18;
                inInnerScrollbar =
                  (scroller.scrollHeight > scroller.clientHeight && nearRight) ||
                  (scroller.scrollWidth > scroller.clientWidth && nearBottom);
              }
              if (inOuterScrollbar || inInnerScrollbar) return;
              setOpen(false);
            }}
            className="fixed z-[100] w-64 sm:w-72 max-w-[calc(100vw-16px)] p-2.5 rounded-[8px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink)] shadow-[var(--cv-shadow-raised)] text-left normal-case tracking-normal font-normal leading-relaxed flex flex-col overflow-hidden whitespace-pre-line"
          >
            {title && (
              <span className="block shrink-0 text-[11px] font-semibold text-[var(--cv-accent)] mb-0.5">
                {title}
              </span>
            )}
            <span
              data-infotip-body=""
              tabIndex={bodyScrolls ? 0 : -1}
              onKeyDown={(e) => {
                if (e.key !== "Tab") return;
                e.preventDefault();
                if (e.shiftKey) {
                  buttonRef.current?.focus();
                } else if (linkPath && linkRef.current) {
                  linkRef.current.focus();
                } else {
                  focusAfter(buttonRef.current as HTMLButtonElement, tipRef.current);
                }
              }}
              className="block min-h-0 overflow-y-auto text-[11.5px] text-[var(--cv-ink-muted)] whitespace-pre-line"
            >
              {body}
            </span>
            {linkPath && (
              <a
                ref={linkRef}
                href={linkPath}
                onClick={(e) => {
                  e.stopPropagation();
                  if (onNavigate) {
                    e.preventDefault();
                    setOpen(false);
                    onNavigate(linkPath);
                  }
                }}
                onBlur={(e) => {
                  const next = e.relatedTarget as Node | null;
                  if (next && (wrapperRef.current?.contains(next) || tipRef.current?.contains(next))) {
                    return;
                  }
                  scheduleHide();
                }}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.stopPropagation();
                    skipFocusOpenRef.current = true;
                    setOpen(false);
                    buttonRef.current?.focus();
                  } else if (e.key === "Tab" && e.shiftKey) {
                    e.preventDefault();
                    buttonRef.current?.focus();
                  } else if (e.key === "Tab" && !e.shiftKey) {
                    e.preventDefault();
                    focusAfter(buttonRef.current as HTMLButtonElement, tipRef.current);
                  }
                }}
                className="mt-1.5 shrink-0 inline-block text-[11.5px] font-semibold text-[var(--cv-accent)] hover:underline"
              >
                {linkLabel || "Open the fix"} →
              </a>
            )}
          </span>,
          document.body,
        )}
    </span>
  );
};
