import { HelpCircle } from "lucide-react";
import React, { useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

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
    term: "Section 112A (Equity LTCG)",
    explanation:
      "Long-term capital gains on Indian equities and equity mutual funds. The rate and yearly exemption depend on the selected financial year and follow the dated tax rule table.",
  },
  SEC_111A: {
    term: "Section 111A (Equity STCG)",
    explanation:
      "Short-term capital gains on listed Indian equities and equity-oriented mutual funds. The rate depends on the transfer date and selected financial year and follows the dated tax rule table.",
  },
  SEC_50AA: {
    term: "Section 50AA (Debt & Specified MFs)",
    explanation:
      "Gains on specified mutual funds and other debt assets follow the dated tax rule table for the selected financial year. Specified funds acquired on or after the cutoff are treated as short-term and taxed at your slab rate.",
  },
  GRANDFATHERING: {
    term: "31 Jan 2018 Grandfathering",
    explanation:
      "For equity shares and equity MFs bought before 1 Feb 2018, the cost of acquisition is stepped up to the Fair Market Value on 31 Jan 2018 (capped at sale price, adjusted for post-2018 splits).",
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
    term: "IFOS (Income from Other Sources)",
    explanation:
      "Dividends, SGB semi-annual interest, and taxable EPF interest (> ₹2.5 L/yr employee contribution) are taxed at your normal income tax slab under IFOS. Dividends from Indian companies and funds received before 1 April 2020 follow the rules shown for that year.",
  },
} as const;

export type GlossaryKey = keyof typeof GLOSSARY;

export interface InfoTipProps {
  term?: GlossaryKey;
  label?: string;
  explanation?: string;
  children?: React.ReactNode;
}

const EDGE_GAP = 8;

/**
 * Accessible hover + focus popover explaining Indian finance & tax terminology.
 *
 * The popover is drawn on the page body and kept inside the window, so a scrolling table or a
 * narrow screen never cuts it off.
 */
export const InfoTip: React.FC<InfoTipProps> = ({ term, label, explanation, children }) => {
  const [open, setOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const tipRef = useRef<HTMLSpanElement>(null);
  const tipId = useId();
  const entry = term ? GLOSSARY[term] : undefined;
  const title = label || entry?.term || "";
  const body = explanation || entry?.explanation || "";

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const tip = tipRef.current;
      const button = buttonRef.current;
      if (!tip || !button) return;
      const anchor = button.getBoundingClientRect();
      const { width, height } = tip.getBoundingClientRect();
      const maxLeft = document.documentElement.clientWidth - width - EDGE_GAP;
      const left = anchor.left + anchor.width / 2 - width / 2;
      const above = anchor.top - height - EDGE_GAP;
      tip.style.left = `${Math.max(EDGE_GAP, Math.min(left, maxLeft))}px`;
      tip.style.top = `${above >= EDGE_GAP ? above : anchor.bottom + EDGE_GAP}px`;
    };
    place();
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open, title, body]);

  return (
    <span
      className="relative inline-flex items-center gap-1 align-middle"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      {children}
      <button
        ref={buttonRef}
        type="button"
        aria-label={title ? `Explain ${title}` : "More information"}
        aria-describedby={open ? tipId : undefined}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={(e) => {
          e.stopPropagation();
          setOpen(true);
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
            className="fixed z-[100] w-64 sm:w-72 p-2.5 rounded-[8px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink)] shadow-[var(--cv-shadow-raised)] text-left normal-case tracking-normal font-normal leading-relaxed pointer-events-none"
          >
            {title && (
              <span className="block text-[11px] font-semibold text-[var(--cv-accent)] mb-0.5">
                {title}
              </span>
            )}
            <span className="block text-[11.5px] text-[var(--cv-ink-muted)]">{body}</span>
          </span>,
          document.body,
        )}
    </span>
  );
};
