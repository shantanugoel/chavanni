# Design language

Chavanni is a modern Indian passbook. Its default theme, Passbook, has khadi paper, indigo ink, vermilion and marigold accents, serif figures, square corners, and ruled ledger tables. It should read like a financial document, not a SaaS dashboard.

## Principles

1. **Numbers first.** Every screen leads with exact, aligned, clearly labelled figures.
2. **Scope is always visible.** The active Family/PAN, asset bucket, and period stay anchored in the top bar.
3. **Review before commit.** Statement imports show `+ New`, `= Duplicate`, and `! Conflict` counts before writing.
4. **Never rely on colour alone.** Gains, losses, and reconciliation states pair colour with `▲`, `▼`, a plain `+` or `−`, or explicit labels.
5. **Private by default.** `P` masks every rupee amount with fixed-width `₹ •••••` placeholders (not CSS blur, which leaks digit count). PANs are always `••••••XXXX` (`<PanText>` in `lib/pan.ts`), with an eye button to reveal one PAN; privacy mode hides all. Pickers show only label and masked PAN. NPS PRANs are masked by account kind; labels never show a raw PRAN. Tier I holdings carry a visible **Locked** label.
6. **Plain words.** Say it once where it changes a decision. Labels are sentence-case, direct, action-oriented (`Commit`, `Export Schedule 112A CSV`). One visible caveat per screen; full legal detail stays in the metric's explanation or a disclosure.

## Colour, type and motion

[Design system](design-system.md) has the tokens, type scale, corners, motion and focus rings, and the seven themes. Fonts are self-hosted, never from a CDN. Charts (ECharts) read the theme's colours through `frontend/src/charts/theme.ts`.

## Numbers and money

All figures render through `<Money>` and `<ReturnBadge>` (`frontend/src/components/money/Money.tsx`):

| Case | Format |
| --- | --- |
| INR in tables/detail | Indian grouping (`₹4,21,38,560`); whole rupees in dense tables, exact figures in detail and exports |
| INR in summaries/axes | Compact `₹1.25 L`, `₹4.21 Cr` |
| Change | `▲ +₹12,430 (+2.4%)` / `▼ −₹12,430 (−2.4%)` with true minus `−`; lists that show one on every row leave out the triangle |
| Returns | Always labelled `Portfolio TWR · portfolio` / `Your Money (XIRR)` to one decimal place (`p.a.` when annualised) |
| Unavailable | `—`, never `₹0` |
| Bonus-stripping adjustment | Shown separately from paid cost/invested with the "Not verified" note; tax cost includes it, paid cost stays what was paid |
| Privacy mode | Fixed-width `₹ •••••`; percentages stay visible |

Data quality uses one shared `<QualityBadge>` (`components/common/QualityBadge.tsx`) reading the API's `quality` object from `core/ledger/quality.py` (`exact`, `estimated`, `unknown`, `incomplete`). It names the reason in plain words, says how many items and how much value are affected (or that the amount is unknown), and links to the screen that fixes it. Keyboard focus, hover, and touch open the explanation. Exact figures show no badge; unknown values render as `—`. Never present a statement value or date as a known cost or purchase date.

Feed freshness reads `Prices as of 16 Dec · Last checked 23:30` (IST; time alone when today) and follows the data date, not run time.

## Layout and navigation

```mermaid
flowchart LR
  rail["Left rail: Portfolio, Operations, Tax & System"] --- main["Top scope bar + ledger area"] --- panel["Slide-over/docked panel: detail or manual entry"]
```

- **Left rail (`AppShell.tsx`):** **Portfolio** — Summary, Holdings, Quality, Look-through; **Operations** — Inbox, Reconcile; **Tax & System** — Tax, Settings. Plain-text counts sit beside Quality, Inbox, and Reconcile where relevant. No desktop icons; the ¼ coin seal and serif wordmark head the rail.
- **Scope bar:** anchored on Summary, Holdings, Quality, Look-through, Tax, and Reconcile (`Family` or a PAN, plus bucket `All`, `MFs`, `Stocks`, `ETFs`, `NPS`, `Fixed/Gold`), alongside privacy, theme, command palette, shortcuts help, and sign-out.
- **Detail panel (`RightPanel.tsx`):** from 1440 px it docks beside the table non-modally (focus stays on the page, Esc closes and returns focus). Below 1440 px it is a modal slide-over that traps focus. It is deep-linked by URL hash (`#holdings?instrument=<id>`). Manual saves show a banner naming the account saved to.
- **Keyboard:** `⌘/Ctrl+K` command palette, `P` privacy, `/` filters the active table, `?` shortcut reference, `Esc` closes drawers/dialogs, and `g` + `o/h/d/t/i/r/l/s` jumps to Summary, Holdings, Quality, Tax, Inbox, Reconcile, Look-through, Settings.

## Components, states and copy

- **Primitives (`frontend/src/components/`):** `LedgerTable` (TanStack Table 8 with sticky header/first column, sorting, `/` filtering, double-ruled totals; phone cards use the same filtered rows), `LedgerChart` (ECharts 6), `CommandPalette`, `InfoTip`, and `Switch`. Quality states are dotted-underlined mono labels, not boxed pills. A list item (`TwoLineRow`) is two lines: the name with its figure, then one quiet line. Only something the person has to act on goes below that. The rest opens with a tap, and rows with nothing to report fold into one. `Mark` is an icon in place of a word that repeats down a list. A kind that is rare keeps its word beside the icon. A line under a label has to add something the label doesn't say.
- **Loading and errors:** skeleton cards while loading; errors inline beside their cause, with a top banner for app-wide/sync faults. An unreachable server shows "Chavanni can't be reached" with Try again. A tab older than the server shows a quiet line with **Reload**, and never reloads by itself. A failed refresh keeps the last figures with a note and clears when loading succeeds; it hides stale figures when scope changes so they never sit under another person's name. A failed save with a save key says the entry may already be saved and retrying is safe.
- **Empty and first-run states:** every empty screen says what will appear and what to do next; neutral states such as Reconcile's "Nothing checked yet" never look green or passed. An empty install offers **Import statements** (recommended, with detailed CAS steps) or **Explore with sample data**, which shows a permanent **Sample data** banner with **Leave** on every page.
- **Tax footer:** the Tax screen and exports carry the persistent footer from `rules_disclaimer`: *"Estimate, not tax advice. Rules checked against published sources on <date>. Not reviewed by a tax professional."* The date comes from `RULES_CHECKED_ON`, never from the frontend.
- **Accessibility:** desktop-first for Linux browsers at 1280 px+, responsive bottom navigation and `More` sheet on phones, WCAG 2.2 AA contrast, visible focus rings, and masked values announced as "amount hidden".
