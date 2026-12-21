# Design Language

Chavanni is a calm, light workspace for family money: a soft grey page, white rounded cards with hairline borders, one warm orange for data and marks, and Geist type. Figures stay exact and aligned; decoration never competes with them.

1. **Numbers come first.** Every screen leads with exact, aligned, clearly labeled figures.
2. **Scope is always visible.** The active Family/PAN, asset bucket, and period stay anchored in the top bar.
3. **Review before you commit.** Statement imports show `+ New`, `= Duplicate`, and `! Conflict` counts before writing to the ledger.
4. **Never rely on color alone.** Gains, losses, and reconciliation states always pair color with `▲`, `▼`, or explicit labels.
5. **Private by default.** One key (`P`) masks every rupee amount across tables and charts using fixed-width `₹ •••••` placeholders rather than CSS blur (which leaks digit count). PANs are always masked to `••••••XXXX` (`<PanText>`, `lib/pan.ts`); each shown PAN has an eye button that reveals that one PAN, and privacy mode masks them all with no reveal. Pickers and option lists only ever show the label and the masked PAN. An NPS PRAN is masked the same way by account kind (`******XXXX` in API, logs and MCP output, `••••••XXXX`/last four in screens) and account labels never show the raw PRAN; fund folios and other account numbers stay as stored, and logs only mask PRANs known from the database or following the word PRAN, never ordinary 12-digit numbers such as times. Tier I NPS holdings carry a visible **Locked** label that stays on one line on phones. On phones the NPS table keeps value and gain visible without sideways scrolling (cost, NAV and XIRR move under the scheme name), and a delete confirmation spans the full width of its row. A holding's Transactions table keeps its delete button in view at 390 px without sideways scrolling (the account moves under Type), and phone holding cards wrap long names at spaces beside Locked and a long quality badge while showing one "X of Y holdings" count while searching. The NPS charge form asks which account to use when several hold the scheme.

## Users, Devices & Accessibility

- **Desktop-first:** Designed for Linux browsers at 1280px+ with full keyboard and pointer ergonomics. Tablets and phones receive a responsive bottom navigation bar and `More` sheet.
- **Accessibility:** WCAG 2.2 AA contrast with visible 2px `--cv-accent` focus rings. Primary navigation and actions support keyboard shortcuts, and masked values announce `"amount hidden"` to screen readers.

## Tokens & Typography

Raw values live in `frontend/src/styles/theme.css` as CSS custom properties (`--cv-*`), one set for light and one for dark, with `system` as the default. Tailwind's `@theme` block turns them into utilities, and components use only those: `bg-surface-raised`, `text-ink-muted`, `border-rule`, `rounded-lg`, `text-sm`. Do not write hex colours, pixel font sizes or `var(--cv-*)` class names in a component.

| Role | Light | Dark | Use |
| --- | --- | --- | --- |
| `page` / `surface` | `#f5f5f5` / `#ffffff` | `#101010` / `#161616` | Page and sidebar / the content sheet |
| `surface-raised` / `surface-sunken` | `#ffffff` / `#fafafa` | `#1c1c1c` / `#141414` | Cards and fields / table headers and card frames |
| `hover` / `track` / `selected` | `#f4f4f5` / `#efeff0` / `#ececed` | `#262626` / `#262626` / `#232323` | Hover fill / meter and segment tracks / selected row in a menu |
| `ink` / `ink-body` / `ink-muted` | `#202020` / `#2d2d2d` / `#696969` | `#ededed` / `#d6d6d6` / `#a0a0a0` | Headings and figures / body / labels |
| `rule` / `rule-strong` | `#ececec` / `#dedede` | `#2a2a2a` / `#383838` | Card and row lines / field and button borders |
| `primary` | `#2d2d2d` | `#ededed` | The main action on a screen |
| `brand` | `#fd4b23` | `#fd6a48` | Marks, bars and charts. Never body text: it is below 4.5:1 |
| `accent` / `accent-soft` | `#c2361a` / `#fff1ed` | `#f99b86` / `#3d1f18` | Links, focus rings and text that needs the warm tone |
| `gain` / `loss` | `#0f7d4f` / `#c4282e` | `#4ade80` / `#f87171` | Positive and negative figures (always with `▲`/`▼`) |
| `warning` / `error` | `#8a6000` / `#c4282e` | `#f1ad41` / `#f87171` | Stale labels and conflicts / validation errors |

- **Contrast:** text tokens pass WCAG AA (4.5:1) on every surface and on their own `-soft` fill, in both themes.
- **Charts:** `--cv-chart-1` … `--cv-chart-6` are the only series colours, each at least 3:1 against a card. `charts/theme.ts` reads them when a chart draws; `charts/options.ts` holds the shared axes, legend and tooltip.
- **Type:** Geist for the interface and figures (tabular), Geist Mono for ISINs, folios, PANs, keys and commands. Both are self-hosted through `@fontsource-variable`, with no CDN. Sizes run `2xs` 11, `xs` 12, `sm` 13, `base` 14, `md` 15, `lg` 16, `xl` 18, `2xl` 22, `3xl` 28 and `4xl` 40 px. Use medium weight for emphasis and semibold for page titles and the headline figure. Only table headers are uppercase.
- **Shape:** 6 px chips, 8 px fields and icon buttons, 10 px menus, 14 px cards, 22 px content sheet; buttons and badges are pills.
- **Sizes grow with the reader's text size:** type is in rem, and so is spacing, so a larger browser text size scales the page instead of overlapping it. Small sizes reset letter spacing, so a label inside a large figure is not squeezed.
- **Layers:** `z-nav`, `z-header`, `z-popover`, `z-dialog` and `z-tooltip`, lowest first. The top bar height is `--spacing-header`; anything that sticks below it uses that token.
- **Motion:** 150 ms for hover and press, 200 ms for switches and the slide-over panel, ease-out; disabled under `prefers-reduced-motion`. Numbers never animate.

## Phones, touch and loading

- **Touch:** hover styles only apply where a precise pointer can hover (`@custom-variant hover` in `theme.css`), so a tap never leaves a hover stuck. Every control has an `:active` press state instead. Taps fire at once (`touch-action: manipulation`), the grey tap flash is off, and a long press does not select a button's label. Text that is content stays selectable.
- **Fields:** text in fields is 16px on phones and touch screens, so iOS does not zoom in on focus. Zoom is never disabled. Amount fields use `inputMode="decimal"`.
- **Screen edges:** the viewport covers the notch (`viewport-fit=cover`); the top bar, bottom navigation, page and panels pad themselves with `env(safe-area-inset-*)`. Heights use `dvh`. The browser bar takes the page colour of the active theme.
- **Nothing moves while loading:** a section that loads on its own sits below the content it would otherwise push down (NPS on Holdings), status badges float instead of taking space, and the Geist fallbacks are measured to Geist's width and line metrics so text does not re-wrap when the font arrives.
- **Wide content:** tables and other wide boxes scroll inside a `ScrollArea`, which is keyboard-reachable, named for screen readers, and fades its right edge while there is more to see.
- **Worst-case data (development only):** `pnpm --dir frontend dev` shows a Demo data / Worst case switch at the bottom of the screen (`src/dev/`). Worst case rewrites API responses with the longest real names, non-Latin and emoji family labels, long folio labels, and amounts a thousand times larger. Check new screens with it at 390 px, 1440 px and 125% text size. It is not part of production builds.

## Numbers & Money

All monetary figures and return rates render through `<Money>` and `<ReturnBadge>` (`frontend/src/components/money/Money.tsx`):

| Case | Format |
| --- | --- |
| INR in tables & detail panels | Indian grouping (`₹4,21,38,560`), whole rupees in dense tables, exact figures in detail/exports |
| INR in Summary figures & chart axes | Compact `₹1.25 L`, `₹4.21 Cr` |
| Change / delta | `▲ +₹12,430 (+2.4%)` / `▼ −₹12,430 (−2.4%)` using true minus `−` |
| Returns | Always labeled `TWR · portfolio` or `XIRR · your money` to 1 decimal place (`p.a.` when annualised) |
| Unavailable data | `—`, never `₹0` |
| Bonus-stripping tax adjustment | Shown separately from paid cost/invested: "Bonus-stripping adjustment" with the "Not verified" note on the holding, lot and Tax rows; paid cost stays "Invested" / cost basis, tax cost and average cost include the adjustment |
| Data quality | One shared `<QualityBadge>` (`components/common/QualityBadge.tsx`) reads the API's `quality` object from `core/ledger/quality.py` (states `exact`, `estimated`, `unknown`, `incomplete`). It names the reason in plain words, says how many items and how much value are affected (or that the amount is not known), and links to the screen that fixes it. Keyboard focus, hover and touch all open the explanation. Exact figures show no badge; unknown values render as `—`, never `₹0`. Never show a statement value or date as a known cost or purchase date |
| Feed freshness | `Prices as of 16 Dec · Last checked 23:30` (IST; the time alone when it is today). Staleness follows the data date, not the run time |
| Privacy mask active | Fixed-width `₹ •••••` (percentages stay visible) |

## Layout, Navigation & Shortcuts

```mermaid
flowchart LR
  rail["Left rail: Portfolio, Operations, Tax & System"] --- main["Top scope bar + main ledger area"] --- panel["Slide-over right panel: detail / manual entry"]
```

- **Navigation (`components/shell/`):** `navigation.ts` lists the screens once, for both the desktop `Sidebar` and the phone `MobileNav`. The sidebar groups them as **Portfolio** (Summary, Holdings, Quality, Look-through), **Operations** (Imports, Reconcile) and **Tax & System** (Tax, Settings), with an icon and label each, icons only between 768 and 1279 px. Counts sit beside `Quality` (items to fix), `Imports` (stale feeds/statements) and `Reconcile` (unit mismatches). The current screen is marked with `aria-current="page"`.
- **Scope bar:** Anchored at the top on portfolio, quality, tax, reconcile, and look-through views (`Family` or individual PAN + asset filter `All`, `MFs`, `Stocks`, `ETFs`, `NPS`, `Fixed/Gold`), alongside privacy toggle, theme switcher, command palette trigger, shortcuts help, and sign-out.
- **Non-modal right panel (`RightPanel.tsx`):** From 1500 px, houses `HoldingDetailPanel` and `ManualEventPanel` without obscuring the underlying table or trapping Tab: focus stays on the page, Tab follows page order, Esc still closes the panel and returns focus to the row. Resizing across 1500 px keeps focus where it is, even in a form field; opening another row's panel while one is open makes Esc return to that second row. Below 1500 px it is a modal slide-over that traps focus. The command palette sits above an open panel, and only the topmost layer handles Tab and Escape. Deep-linked via URL hash (`#holdings?instrument=<id>`). A saved manual entry shows a status banner naming the account it went to, for example "Saved in Zerodha · HOME-1-111Q".
- **Keyboard shortcuts:** `⌘/Ctrl+K` opens `CommandPalette`, `P` toggles privacy masking, `/` filters the active `LedgerTable`, `?` opens the shortcut reference, `Esc` closes drawers/dialogs, and `g` + `o / h / d / t / i / r / l / s` jumps directly to each screen. Tab past an "Explain …" button with a fix link goes to the link, the next Tab goes on to the next page control (not back to the top), and Shift+Tab returns to the button; tabbing through Summary, Holdings, Look-through, Tax and an open holding panel reaches every control, including modal panel controls. While a PAN change re-previews, Commit is disabled and says "Checking…" rather than remembering the click. When Chavanni cannot be reached the page says "Chavanni can't be reached" and offers Try again instead of staying on Loading.

## Components, States & Copy

- **Shared controls (`frontend/src/components/ui/`):** `Button`, `ButtonLink`, `IconButton`, `Input`, `Select`, `SegmentedControl`, `Badge`, `StatCard`, `CardHeader`, `PageHeader` and `Meter`. Screens compose these and add only layout classes (width, margin, grid). Add a variant there instead of styling a one-off control. One `primary` button per group of actions.
- **Icons (`components/ui/icons.tsx`):** Hugeicons, stroke rounded, free set. This file is the only place that imports them, one by one, under names that say what they mean here (`TaxIcon`, `TransferIcon`). Icons are hidden from screen readers; the control around them carries the name.
- **App components (`frontend/src/components/common/`):** `LedgerTable` (TanStack Table 8 with sticky headers, sticky first column, sorting, `/` filtering, and a totals footer; phone card views use the same filtered, sorted rows and totals), `LedgerChart` (ECharts 6), `CommandPalette`, `InfoTip`, and `ToggleSwitch`. Quality states are dotted-underlined labels, never boxed pills, so they are not mistaken for a status badge; the mutable cost warning appears once as an exception line under net worth.
- **Loading & errors:** Skeleton cards appear while loading tabs; errors render inline next to their cause with a top banner reserved for app-wide or sync faults. A read that cannot reach the server shows "Chavanni can't be reached" with a Try again button. A failed refresh on an open page shows the error and Try again beside the last figures with a note they are from the last successful load, and hides them when the person or scope changed so figures never stand under another person's name; the message clears when loading succeeds. A failed save form request with a save key says the entry may already be saved and pressing Save again is safe; other failed writes just say the server can't be reached.
- **Voice & disclaimers:** Say it once, where it changes a decision. Sentence-case, direct, action-oriented labels (`Commit`, `Export Schedule 112A CSV`); labels, not narration. One visible caveat per screen; full legal detail stays in the metric's explanation or a Basis disclosure. The `Tax` screen carries a persistent footer from `rules_disclaimer` in the API: *"Estimate, not tax advice. Rules checked against published sources on <date>. Not reviewed by a tax professional."* The date comes from `RULES_CHECKED_ON` beside the rule table, never from the frontend. Plain-language copy describes imports, balances and history; technical format names stay beside a plain description only where users need to recognise their files.
- **Phones:** Uncovered holdings on Look-through use cards at phone width (name, value, class, reason full width, disclosure) while the desktop table keeps all columns; the reason is never squeezed into a narrow column.
- **First run, empty states & sample data:** Every screen with no data shows what will appear there and what to do next; a neutral state such as Reconcile's "Nothing checked yet" never uses green or looks like a passed check. An empty installation opens with two starting choices (import a statement or explore sample data), with the detailed CAMS/KFintech CAS recommended and short steps included. While sample data is open, a permanent "Sample data" banner with a **Leave** button stays visible on every page, including phone width and dark/light themes, and every page shows the same layout as real data with made-up figures.
