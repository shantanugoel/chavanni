import React from "react";

/**
 * One drawing per idea, on a 24 grid with a 1.5 line, in the ink of the words around it. Gold is only
 * ever what is yours: the money, or your part of something. Each drawing acts out what its word means
 * when it plays (marks.css): a coin drops into the bag and the bag fills, a price tag turns over and is
 * money. `mk-level` and `mk-ghost` are parts seen only while it plays. A drawing at rest is whole, so
 * nothing is lost where motion is off. A nested <svg> is a window that hides what is outside it.
 */
const BAG = "M5.4 8.5h13.2l1 10a2 2 0 0 1-2 2.2H6.4a2 2 0 0 1-2-2.2z";
const TAG = "M12.7 3.5H19A1.5 1.5 0 0 1 20.5 5v6.3a2 2 0 0 1-.6 1.4l-7.2 7.2a2 2 0 0 1-2.8 0l-5.8-5.8a2 2 0 0 1 0-2.8l7.2-7.2a2 2 0 0 1 1.4-.6z";
const WALLET = "M5.8 11.3h12.4a2 2 0 0 1 2 2v5.2a2 2 0 0 1-2 2H5.8a2 2 0 0 1-2-2v-5.2a2 2 0 0 1 2-2z";
const CLASP = "M20.2 14.2h-3.4a1.7 1.7 0 0 0 0 3.4h3.4";
const FLAG = "M7 4c2.6-1.4 4.9 1.2 7.4.3 1.8-.7 3.2-.9 5-.4v7.9c-1.8-.5-3.2-.3-5 .4-2.5.9-4.8-1.7-7.4-.3z";
const BARS = "M2.8 19.5 4.7 13.5h5.1l1.9 6zM12.3 19.5l1.9-6h5.1l1.9 6zM7.5 13.5 9.4 7.5h5.2l1.9 6z";
const PIG = "M4.7 13.3c0-3.3 3-5.6 7-5.6 1.2 0 2.2.2 3.1.5l2.5-1.5v3.2c.8.7 1.3 1.5 1.6 2.4h1.5v3.9h-2.1c-.5.9-1.1 1.5-1.9 2v2.1h-3v-1.2a12 12 0 0 1-3.2 0v1.2h-3v-2.3c-1.6-1.1-2.5-2.7-2.5-4.7z";
const SAFE = "M5.2 4h12.6a2 2 0 0 1 2 2v10.5a2 2 0 0 1-2 2H5.2a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z";
const DROP = "M12 2.8c2.9 3.3 4.9 5.7 4.9 8.3a4.9 4.9 0 0 1-9.8 0c0-2.6 2-5 4.9-8.3z";
const PAGE = "M7.2 3.5H14l4.8 4.8v10.2a2 2 0 0 1-2 2H7.2a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2z";
const NOTE = "M6.2 5h11.6v15.5l-1.95-1.5-1.95 1.5L12 19l-1.9 1.5L8.15 19 6.2 20.5z";
const MAIL = "M5.5 6.5h13a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z";
const SIGN = "M10.3 4.6 3.3 17a2 2 0 0 0 1.7 3h14a2 2 0 0 0 1.7-3l-7-12.4a2 2 0 0 0-3.4 0z";

export const GLYPHS = {
  // What happened to the money

  /** Something drops into the bag, and the bag fills. */
  buy: (
    <>
      <path className="mk-level mk-level-up" d={BAG} />
      <circle className="mk-coin mk-ghost mk-buy-item" cx="12" cy="14.5" r="2.1" />
      <path d={BAG} />
      <path d="M8.75 11.6V7.1a3.25 3.25 0 0 1 6.5 0v4.5" />
    </>
  ),
  /** The price tag turns over, and its other side is money. */
  sell: (
    <g className="mk-sell-turn">
      <path d={TAG} />
      <circle className="mk-solid" cx="16.2" cy="7.8" r="1.5" />
      <path className="mk-ghost mk-sell-money" strokeWidth="1.5" d="M8.2 10.6h5.2M8.2 12.9h5.2M8.2 10.6h1.5a2.3 2.3 0 0 1 0 4.6H8.2l3.2 2.7" />
    </g>
  ),
  /** Money lands in an open hand. */
  dividend: (
    <>
      <path className="mk-rupee mk-div-money" d="M9 2.7h6.2M9 5.5h6.2M9 2.7h2a2.8 2.8 0 0 1 0 5.6H9l3.9 3.3" />
      <g className="mk-div-hand">
        <path d="M2.8 15.4h3.4l2.8 1.7h4.3a1.5 1.5 0 0 1 0 3h-3.6M14.6 18.6l3.8-1.9a1.5 1.5 0 0 1 1.7 2.5l-5.2 2.9H7.2l-4.4-1.7" />
      </g>
    </>
  ),
  /** The two rings of the % fill up, one after the other: money adding to money. */
  interest: (
    <>
      <path d="M18 6 6 18" />
      <circle className="mk-gilt mk-int-1" cx="7.4" cy="7.4" r="3.2" />
      <circle cx="7.4" cy="7.4" r="3.2" />
      <circle className="mk-gilt mk-int-2" cx="16.6" cy="16.6" r="3.2" />
      <circle cx="16.6" cy="16.6" r="3.2" />
    </>
  ),
  /** A coin goes into the wallet, and what is inside rises. */
  putIn: (
    <>
      <svg width="24" height="11.3" viewBox="0 0 24 11.3">
        <g className="mk-in-coin">
          <circle className="mk-coin" cx="10" cy="7.6" r="4.4" />
        </g>
      </svg>
      <path className="mk-level mk-level-up" d={WALLET} />
      <path d={WALLET} />
      <path d={CLASP} />
    </>
  ),
  /** A coin comes out of the wallet, and what is inside falls. */
  takenOut: (
    <>
      <svg width="24" height="11.3" viewBox="0 0 24 11.3">
        <g className="mk-out-coin">
          <circle className="mk-coin" cx="10" cy="5.2" r="3.4" />
        </g>
      </svg>
      <path className="mk-level mk-level-down" d={WALLET} />
      <path d={WALLET} />
      <path d={CLASP} />
    </>
  ),
  /** A flag is planted, then unfurls: this is where the record starts. */
  opening: (
    <>
      <path d="M3.5 20.5h9" />
      <g className="mk-open-pole">
        <path d="M7 3.5v17" />
        <g className="mk-open-flag">
          <path d={FLAG} />
        </g>
      </g>
    </>
  ),
  /** What was in one place goes over to the other. */
  moved: (
    <>
      <path className="mk-draw mk-move-arc" pathLength={1} d="M6.2 8.6V7.4a2.6 2.6 0 0 1 2.6-2.6h9" />
      <path className="mk-move-tip" d="m15.4 2.2 2.6 2.6-2.6 2.6" />
      <path d="M4.5 12h3.4a1.5 1.5 0 0 1 1.5 1.5v5a1.5 1.5 0 0 1-1.5 1.5H4.5A1.5 1.5 0 0 1 3 18.5v-5A1.5 1.5 0 0 1 4.5 12z" />
      <path d="M14.6 10h5a1.5 1.5 0 0 1 1.5 1.5v7a1.5 1.5 0 0 1-1.5 1.5h-5a1.5 1.5 0 0 1-1.5-1.5v-7a1.5 1.5 0 0 1 1.5-1.5z" />
      <circle className="mk-coin mk-move-dot" cx="17.1" cy="15" r="1.8" />
    </>
  ),
  /** The box opens and something extra comes out. */
  bonus: (
    <>
      <path d="M5 11.6v6.9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6.9M12 11.6v8.9" />
      <g className="mk-bonus-lid">
        <path d="M4.6 8h14.8a.9.9 0 0 1 .9.9v1.8a.9.9 0 0 1-.9.9H4.6a.9.9 0 0 1-.9-.9V8.9a.9.9 0 0 1 .9-.9z" />
        <path d="M12 8c-1-3.2-2.6-4.6-4.2-4.3-1.9.4-1.9 3 .1 3.8C9 8 10.6 8 12 8zM12 8c1-3.2 2.6-4.6 4.2-4.3 1.9.4 1.9 3-.1 3.8C15 8 13.4 8 12 8z" />
      </g>
      <path className="mk-coin mk-ghost mk-bonus-star" d="M12 3.2c.5 2.7 1.5 3.7 4.2 4.2-2.7.5-3.7 1.5-4.2 4.2-.5-2.7-1.5-3.7-4.2-4.2 2.7-.5 3.7-1.5 4.2-4.2z" />
    </>
  ),
  /** One becomes two. */
  split: (
    <>
      <path d="M12 20.5v-3.3c0-4.6-6-4.2-6-8.9M12 17.2c0-4.6 6-4.2 6-8.9" />
      <circle className="mk-coin mk-split-l" cx="6" cy="5.4" r="2.3" />
      <circle className="mk-coin mk-split-r" cx="18" cy="5.4" r="2.3" />
    </>
  ),
  /** Two become one. */
  merged: (
    <>
      <path d="M12 15.7v-1.2c0-4.6-6-4.2-6-8.9V3.5M12 14.5c0-4.6 6-4.2 6-8.9V3.5" />
      <circle className="mk-coin mk-merge-l" cx="12" cy="18.6" r="2.3" />
      <circle className="mk-coin mk-merge-r" cx="12" cy="18.6" r="2.3" />
    </>
  ),
  /** The needle swings up to a new reading. */
  valued: (
    <>
      <path className="mk-draw mk-val-arc" pathLength={1} d="M4.3 17.8a8.8 8.8 0 1 1 15.4 0" />
      <path className="mk-val-needle" d="m12 13.5 3.9-4.4" />
      <circle className="mk-solid" cx="12" cy="13.5" r="1.6" />
    </>
  ),
  /** Three dots, one after the other: and so on. */
  other: (
    <>
      <circle cx="12" cy="12" r="8.4" />
      <circle className="mk-solid mk-on-1" cx="8.2" cy="12" r="1.2" />
      <circle className="mk-solid mk-on-2" cx="12" cy="12" r="1.2" />
      <circle className="mk-solid mk-on-3" cx="15.8" cy="12" r="1.2" />
    </>
  ),

  // What a holding is

  /** Separate pieces come together into one pot. */
  fund: (
    <>
      <g className="mk-fund-1">
        <path d="M10.8 4.9v16.6a8.3 8.3 0 0 1 0-16.6z" />
      </g>
      <g className="mk-fund-2">
        <path d="M10.8 13.2h8.3a8.3 8.3 0 0 1-8.3 8.3z" />
      </g>
      <g className="mk-fund-3">
        <path className="mk-gilt" d="M14.2 3.5a7.7 7.7 0 0 1 6.3 6.3h-6.3z" />
        <path d="M14.2 3.5a7.7 7.7 0 0 1 6.3 6.3h-6.3z" />
      </g>
    </>
  ),
  /** One lit window in a company's building is yours. */
  share: (
    <>
      <path d="M6 20.5v-15a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v15M3.5 20.5h17M10.3 20.5v-3.7h3.4v3.7" />
      <circle className="mk-solid mk-lit-1" cx="9.6" cy="8" r="0.95" />
      <circle className="mk-solid mk-lit-2" cx="14.4" cy="8" r="0.95" />
      <circle className="mk-solid mk-lit-3" cx="9.6" cy="12.5" r="0.95" />
      <circle className="mk-coin mk-lit-4" cx="14.4" cy="12.5" r="1.6" />
    </>
  ),
  /** Layers are laid one on another: a stack you buy in one go. */
  etf: (
    <>
      <path className="mk-lay-1" d="M3.6 16 12 20.4 20.4 16" />
      <path className="mk-lay-2" d="M3.6 12 12 16.4 20.4 12" />
      <g className="mk-lay-3">
        <path d="M12 3.6 20.4 8 12 12.4 3.6 8z" />
      </g>
    </>
  ),
  /** Light runs over the bars and flashes at the corner. */
  gold: (
    <>
      <path className="mk-gilt" d={BARS} />
      <path d={BARS} />
      <path className="mk-ghost mk-gold-light" pathLength={1} d="M2.8 19.5 4.7 13.5h2.8L9.4 7.5h5.2l1.9 6h2.8l1.9 6" />
      <path className="mk-coin mk-gold-flash" d="M19.4 2.4c.3 1.7.9 2.3 2.6 2.6-1.7.3-2.3.9-2.6 2.6-.3-1.7-.9-2.3-2.6-2.6 1.7-.3 2.3-.9 2.6-2.6z" />
    </>
  ),
  /** A coin drops into the pig, and the savings rise. */
  pension: (
    <>
      <circle className="mk-coin mk-pig-coin" cx="10.4" cy="4" r="1.9" />
      <path className="mk-level mk-level-up" d={PIG} />
      <path d={PIG} />
      <circle className="mk-solid" cx="15.3" cy="12.3" r="1.05" />
    </>
  ),
  /** The dial turns and the bolts shoot: put away for a fixed time. */
  deposit: (
    <>
      <g className="mk-safe-bolts">
        <path d="M19.8 8.5h2.2M19.8 14h2.2" />
      </g>
      <path d={SAFE} />
      <path d="M6.5 18.5v2M16.5 18.5v2" />
      <circle cx="11.5" cy="11.25" r="3.7" />
      <path className="mk-safe-dial" d="M11.5 11.25V7.55" />
      <circle className="mk-solid" cx="11.5" cy="11.25" r="1.2" />
    </>
  ),
  /** A drop falls and the water spreads: money that flows. */
  liquid: (
    <>
      <g className="mk-drop-fall">
        <path d={DROP} />
      </g>
      <path className="mk-drop-ring" d="M5.5 19.6c2.2 1.7 10.8 1.7 13 0" />
    </>
  ),
  /** The umbrella opens as the rain comes. */
  retirement: (
    <>
      <path className="mk-ghost mk-rain" d="M8 .5v2M16 .5v2M12-1v2" />
      <g className="mk-umbrella">
        <path d="M3.5 12a8.5 8.5 0 0 1 17 0zM12 3.5V2.6" />
      </g>
      <path d="M12 12v6.2a2.3 2.3 0 0 0 4.6 0" />
    </>
  ),
  /** The door opens and the light inside shows. */
  property: (
    <>
      <path d="M6 10.2v8.3a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-8.3M3.5 11.4 12 4.2l8.5 7.2" />
      <path className="mk-coin mk-ghost mk-home-light" d="M9.7 13.7h4.6v6.8H9.7z" />
      <path className="mk-home-door" d="M9.7 20.5v-6.8h4.6v6.8" />
    </>
  ),
  /** The box is unpacked: something with a value of its own. */
  asset: (
    <>
      <path d="M4.4 7.8v8.4l7.6 4.3 7.6-4.3V7.8M12 12.1v8.4" />
      <circle className="mk-coin mk-ghost mk-box-thing" cx="12" cy="7.8" r="2" />
      <path className="mk-box-top" d="m12 3.5 7.6 4.3-7.6 4.3-7.6-4.3z" />
    </>
  ),

  // Where a record came from

  /** The page is read from top to bottom, and its lines come out. */
  statement: (
    <>
      <path d={PAGE} />
      <path d="M14 3.5v4.8h4.8" />
      <path className="mk-draw mk-read-1" pathLength={1} d="M8.7 12.3h6.6" />
      <path className="mk-draw mk-read-2" pathLength={1} d="M8.7 16.1h4.2" />
      <path className="mk-ghost mk-read-bar" d="M2.8 5.5h18.4" />
    </>
  ),
  /** The pencil writes, and the writing appears under it. */
  byHand: (
    <>
      <path className="mk-draw mk-sign" pathLength={1} d="M3.3 20.3c1.5-3.2 2.9-3.4 3.3-1.3.3 1.5 1.4 1.3 2.3.1.8-1.1 1.7-.9 2 .2.2.8.8 1 1.6 1h4.3" />
      <g className="mk-pencil">
        <path d="m11.6 16.6.8-3.6 7.2-7.2a2 2 0 0 1 2.8 2.8l-7.2 7.2z" />
      </g>
    </>
  ),
  /** The contract note is printed, a line at a time. */
  broker: (
    <>
      <svg y="4.2" width="24" height="19.8" viewBox="0 4.2 24 19.8">
        <g className="mk-print">
          <path d={NOTE} />
          <path d="M9.3 9.3h5.4M9.3 13.3h5.4" />
        </g>
      </svg>
      <path d="M3.3 4.2h17.4" />
    </>
  ),
  /** The two halves meet and current passes. */
  app: (
    <>
      <path className="mk-ghost mk-spark" d="M12 6.3V4M12 17.7V20M8.7 5.9 7.5 4.2M15.3 5.9l1.2-1.7" />
      <g className="mk-join-l">
        <path d="M7 8.2h3.2v7.6H7a2 2 0 0 1-2-2v-3.6a2 2 0 0 1 2-2zM5 12H1.8M10.2 10.3h3.3M10.2 13.7h3.3" />
      </g>
      <g className="mk-join-r">
        <path d="M13.8 8.2H17a2 2 0 0 1 2 2v3.6a2 2 0 0 1-2 2h-3.2zM19 12h3.2" />
      </g>
    </>
  ),
  /** The envelope opens and the letter comes up. */
  email: (
    <>
      <svg y="-4" width="24" height="10.5" viewBox="0 -4 24 10.5">
        <g className="mk-ghost mk-letter">
          <path d="M6.5 3h11v12h-11zM9.3 6.5h5.4" />
        </g>
      </svg>
      <path d={MAIL} />
      <path className="mk-flap" d="m4.2 7.8 6.5 5a2.2 2.2 0 0 0 2.6 0l6.5-5" />
    </>
  ),

  // How things stand

  /** The ring closes, then the tick. */
  good: (
    <>
      <circle className="mk-draw mk-ring" pathLength={1} cx="12" cy="12" r="8.6" transform="rotate(-90 12 12)" />
      <path className="mk-draw mk-tick" pathLength={1} d="m8.2 12.3 2.7 2.7 5-5.5" />
    </>
  ),
  /** The hand goes round, and the time that has passed is drawn behind it. */
  due: (
    <>
      <path d="M3.4 12A8.6 8.6 0 0 1 12 3.4" />
      <path className="mk-draw mk-elapsed" pathLength={1} d="M12 3.4A8.6 8.6 0 1 1 3.4 12" />
      <path d="M12 12V6.8" />
      <path className="mk-hand" d="M12 12H7.6" />
    </>
  ),
  /** The mark comes down hard, and its dot flashes twice. */
  problem: (
    <>
      <path d={SIGN} />
      <path className="mk-bang" d="M12 9.3v4.2" />
      <circle className="mk-solid mk-bang-dot" cx="12" cy="16.7" r="1.15" />
    </>
  ),
  /** The ring turns, looking, and the question is written. */
  unknown: (
    <>
      <circle className="mk-look" cx="12" cy="12" r="8.6" strokeDasharray="3.1 2.3" />
      <path className="mk-draw mk-ask" pathLength={1} d="M9.7 9.7a2.4 2.4 0 1 1 3.5 2.2c-.8.4-1.2.9-1.2 1.7" />
      <circle className="mk-solid mk-ask-dot" cx="12" cy="16.3" r="1.05" />
    </>
  ),
  /** The key turns in a lock that stays shut. */
  locked: (
    <>
      <path d="M8.2 11V7.6a3.8 3.8 0 0 1 7.6 0V11" />
      <path d="M6.8 11h10.4a1.8 1.8 0 0 1 1.8 1.8v5.9a1.8 1.8 0 0 1-1.8 1.8H6.8A1.8 1.8 0 0 1 5 18.7v-5.9A1.8 1.8 0 0 1 6.8 11z" />
      <path className="mk-key" d="M12 13.9v3.7" />
    </>
  ),
} satisfies Record<string, React.ReactNode>;

export type GlyphName = keyof typeof GLYPHS;

/** The asset mix chart's colours. The icons are all one ink, so the legend shows each colour beside them. */
const CHART: Partial<Record<GlyphName, string>> = {
  fund: "oklch(0.5 0.115 268)",
  share: "oklch(0.55 0.155 32)",
  gold: "oklch(0.77 0.125 80)",
  etf: "oklch(0.56 0.085 200)",
  pension: "oklch(0.52 0.115 348)",
  deposit: "oklch(0.62 0.1 172)",
  liquid: "oklch(0.58 0.105 235)",
  retirement: "oklch(0.5 0.115 305)",
};

export const chartColour = (name: GlyphName): string => CHART[name] ?? "oklch(0.52 0.105 160)";
