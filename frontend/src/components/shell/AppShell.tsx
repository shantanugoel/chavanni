import {
  Activity,
  ArrowLeftRight,
  Eye,
  EyeOff,
  FileSpreadsheet,
  Inbox,
  Keyboard,
  Layers,
  LayoutDashboard,
  LogOut,
  Monitor,
  Moon,
  MoreHorizontal,
  PieChart,
  RefreshCw,
  Search,
  Settings,
  Sun,
} from "lucide-react";
import React, { useEffect, useRef, useState } from "react";
import { panOptionLabel } from "../../lib/pan";
import { BrandMark } from "../common/BrandMark";

export type NavTab =
  | "overview"
  | "holdings"
  | "health"
  | "tax"
  | "inbox"
  | "reconcile"
  | "overlap"
  | "settings";

export type ThemeMode = "system" | "light" | "dark";

export interface PanOption {
  pan: string;
  /** Opaque id: the value used for the scope and in URLs, never the PAN. */
  pan_id: string;
  label: string;
}

export interface NavBadge {
  count: number;
  tone: "warning" | "info";
}

export interface AppShellProps {
  activeTab: NavTab;
  onSelectTab: (tab: NavTab) => void;
  pans: PanOption[];
  selectedPan: string;
  onSelectPan: (pan: string) => void;
  selectedBucket: string;
  onSelectBucket: (bucket: string) => void;
  privacy: boolean;
  onTogglePrivacy: () => void;
  themeMode: ThemeMode;
  onCycleTheme: () => void;
  onLogout: () => void;
  dataMode?: "real" | "sample";
  sampleMode?: boolean;
  onLeaveSample?: () => void | Promise<void>;
  onOpenCommandPalette: () => void;
  onOpenShortcuts: () => void;
  badges?: Partial<Record<NavTab, NavBadge>>;
  loading?: boolean;
  rightPanel?: React.ReactNode;
  children: React.ReactNode;
}

const NAV_GROUPS: Array<{
  title: string;
  items: Array<{
    id: NavTab;
    label: string;
    shortLabel: string;
    icon: React.ComponentType<{ className?: string }>;
  }>;
}> = [
  {
    title: "Portfolio",
    items: [
      { id: "overview", label: "Overview", shortLabel: "Overview", icon: LayoutDashboard },
      { id: "holdings", label: "Holdings", shortLabel: "Holdings", icon: Layers },
      { id: "health", label: "Data Health", shortLabel: "Health", icon: Activity },
      { id: "overlap", label: "Overlap & Risk", shortLabel: "Overlap", icon: PieChart },
    ],
  },
  {
    title: "Operations",
    items: [
      { id: "inbox", label: "Inbox & Sync", shortLabel: "Inbox", icon: Inbox },
      { id: "reconcile", label: "Reconcile", shortLabel: "Reconcile", icon: ArrowLeftRight },
    ],
  },
  {
    title: "Tax & System",
    items: [
      { id: "tax", label: "Tax & Income", shortLabel: "Tax", icon: FileSpreadsheet },
      { id: "settings", label: "Settings", shortLabel: "Settings", icon: Settings },
    ],
  },
];

const FLAT_NAV = NAV_GROUPS.flatMap((g) => g.items);

const BUCKETS = [
  { id: "all", label: "All" },
  { id: "mutual_funds", label: "MFs" },
  { id: "stocks", label: "Stocks" },
  { id: "etfs", label: "ETFs" },
  { id: "fixed_gold", label: "Fixed/Gold" },
];

const SCOPE_TABS = new Set<NavTab>(["overview", "holdings", "health", "tax", "reconcile", "overlap"]);

export const AppShell: React.FC<AppShellProps> = ({
  activeTab,
  onSelectTab,
  pans,
  selectedPan,
  onSelectPan,
  selectedBucket,
  onSelectBucket,
  privacy,
  onTogglePrivacy,
  themeMode,
  onCycleTheme,
  onLogout,
  dataMode = "real",
  sampleMode = dataMode === "sample",
  onLeaveSample,
  onOpenCommandPalette,
  onOpenShortcuts,
  badges = {},
  loading = false,
  rightPanel,
  children,
}) => {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreButtonRef = useRef<HTMLButtonElement | null>(null);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!moreOpen) return;
    const first = moreMenuRef.current?.querySelector<HTMLButtonElement>("button");
    first?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setMoreOpen(false);
        moreButtonRef.current?.focus();
      }
    };
    const onPress = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!moreMenuRef.current?.contains(target) && !moreButtonRef.current?.contains(target)) {
        setMoreOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPress, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPress, true);
    };
  }, [moreOpen]);

  const ThemeIcon =
    themeMode === "light" ? Sun : themeMode === "dark" ? Moon : Monitor;

  const showScopeBar = SCOPE_TABS.has(activeTab);

  const mobilePrimaryTabs: NavTab[] = ["overview", "holdings", "health", "tax", "inbox"];
  const mobileMoreTabs: NavTab[] = ["reconcile", "overlap", "settings"];

  return (
    <div className="min-h-screen flex bg-[var(--cv-surface)] text-[var(--cv-ink)]">
      {/* Desktop & Tablet Left Rail: 216px >=1280px, 60px 768..1279px */}
      <aside aria-label="Left navigation rail" className="hidden md:flex md:flex-col md:w-[60px] xl:w-[216px] shrink-0 border-r border-[var(--cv-rule)] bg-[var(--cv-rail)] sticky top-0 h-screen">
        <div className="h-[52px] px-3.5 flex items-center gap-2.5 border-b border-[var(--cv-rule)]">
          <BrandMark size={28} />
          <div className="hidden xl:block min-w-0">
            <div className="font-semibold text-[15px] leading-none tracking-tight text-[var(--cv-ink)]">
              Chavanni
            </div>
            <div className="text-[9px] uppercase tracking-[0.12em] font-semibold text-[var(--cv-ink-muted)] mt-1">
              Wealth Ledger
            </div>
          </div>
        </div>

        <nav className="flex-1 py-3 px-2 space-y-4 overflow-y-auto" aria-label="Primary">
          {NAV_GROUPS.map((group) => (
            <div key={group.title} className="space-y-0.5">
              <div className="hidden xl:block px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-[var(--cv-ink-muted)]">
                {group.title}
              </div>
              {group.items.map((item) => {
                const Icon = item.icon;
                const active = activeTab === item.id;
                const badge = badges[item.id];
                return (
                  <button
                    key={item.id}
                    type="button"
                    title={
                      badge && badge.count > 0
                        ? `${item.label} — ${badge.count} item${badge.count === 1 ? "" : "s"} need attention`
                        : item.label
                    }
                    onClick={() => onSelectTab(item.id)}
                    className={`relative w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-[6px] text-[13px] transition-colors ${
                      active
                        ? "bg-[var(--cv-surface-raised)] text-[var(--cv-accent)] font-semibold shadow-[var(--cv-shadow-card)]"
                        : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:bg-[var(--cv-surface-sunken)]"
                    }`}
                  >
                    {active && (
                      <span
                        aria-hidden="true"
                        className="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-r-full bg-[var(--cv-accent)]"
                      />
                    )}
                    <span className="flex items-center gap-2.5 min-w-0">
                      <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                      <span className="hidden xl:inline truncate">{item.label}</span>
                      <span className="sr-only xl:hidden">{item.label}</span>
                    </span>
                    {badge && badge.count > 0 && (
                      <>
                        <span
                          className={`absolute top-0.5 right-0.5 xl:static inline-flex items-center justify-center min-w-[17px] h-[17px] px-1 rounded-full text-[10px] font-semibold ${
                            badge.tone === "warning"
                              ? "bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] border border-[var(--cv-warning)]/40"
                              : "bg-[var(--cv-accent-soft)] text-[var(--cv-accent)]"
                          }`}
                        >
                          {badge.count > 99 ? "99+" : badge.count}
                        </span>
                        <span className="sr-only">
                          {" "}item{badge.count === 1 ? "" : "s"} need attention
                        </span>
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="p-2.5 border-t border-[var(--cv-rule)] space-y-1.5 hidden xl:block">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={onOpenCommandPalette}
              className="flex-1 flex items-center justify-between px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[11px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:border-[var(--cv-rule-strong)] transition-colors"
            >
              <span className="inline-flex items-center gap-1.5">
                <Search className="w-3 h-3" />
                <span>Quick jump</span>
              </span>
              <kbd className="cv-kbd">⌘K</kbd>
            </button>
            <button
              type="button"
              onClick={onOpenShortcuts}
              title="Keyboard shortcuts (?)"
              aria-label="Keyboard shortcuts"
              className="p-1.5 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
            >
              <Keyboard className="w-3.5 h-3.5" />
            </button>
          </div>
          <div className="flex items-center gap-1.5 px-1 text-[11px] text-[var(--cv-ink-muted)]">
            <span className="w-1.5 h-1.5 rounded-full bg-[var(--cv-gain)] shrink-0" />
            <span>Local-first · saved on this computer</span>
          </div>
        </div>
      </aside>

      {/* Main Column + Optional Push Right Panel */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Contextual Top Bar + permanent sample strip */}
        <header className="sticky top-0 z-30 bg-[var(--cv-surface-raised)] border-b border-[var(--cv-rule)]">
        <div className="h-[52px] px-3 sm:px-6 relative flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="md:hidden shrink-0">
              <BrandMark size={24} />
            </div>

            {showScopeBar ? (
              <>
                <span className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)] hidden lg:inline">
                  Scope
                </span>
                <select
                  aria-label="PAN scope"
                  value={selectedPan}
                  onChange={(e) => onSelectPan(e.target.value)}
                  className="text-[13px] font-medium px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink)] max-w-[170px] sm:max-w-none truncate"
                >
                  <option value="">Family (All PANs)</option>
                  {pans.map((p) => (
                    <option key={p.pan_id} value={p.pan_id}>
                      {panOptionLabel(p)}
                    </option>
                  ))}
                </select>

                <div
                  className="hidden sm:inline-flex items-center border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 shrink-0"
                  role="group"
                  aria-label="Asset type"
                >
                  {BUCKETS.map((b) => (
                    <button
                      key={b.id}
                      type="button"
                      aria-pressed={selectedBucket === b.id}
                      onClick={() => onSelectBucket(b.id)}
                      className={`px-2.5 py-1 text-[12px] rounded-[4px] whitespace-nowrap transition-colors ${
                        selectedBucket === b.id
                          ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                          : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                      }`}
                    >
                      {b.label}
                    </button>
                  ))}
                </div>
              </>
            ) : (
              <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--cv-ink)]">
                <span>
                  {FLAT_NAV.find((n) => n.id === activeTab)?.label || "Chavanni"}
                </span>
                <span className="hidden sm:inline text-[12px] font-normal text-[var(--cv-ink-muted)]">
                  · Household-wide
                </span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {loading && (
              <span
                role="status"
                aria-live="polite"
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] border border-[var(--cv-accent)]/40 bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[11px] font-semibold"
              >
                <RefreshCw className="w-3 h-3 animate-spin" />
                <span className="hidden sm:inline">Updating…</span>
              </span>
            )}

            <button
              type="button"
              onClick={onOpenCommandPalette}
              title="Quick jump & search (Ctrl/⌘K)"
              aria-label="Search ⌘K, open quick jump command palette"
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:border-[var(--cv-rule-strong)]"
            >
              <Search className="w-3.5 h-3.5" />
              <span className="hidden xl:inline">Search…</span>
              <kbd className="cv-kbd hidden lg:inline-flex">⌘K</kbd>
            </button>

            <button
              type="button"
              onClick={onTogglePrivacy}
              title="Toggle privacy masking (shortcut: P)"
              aria-pressed={privacy}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[6px] border text-[12px] transition-colors ${
                privacy
                  ? "border-[var(--cv-accent)] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] font-semibold"
                  : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
              }`}
            >
              {privacy ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
              <span className="hidden sm:inline">{privacy ? "Masked" : "Privacy"}</span>
            </button>

            <button
              type="button"
              onClick={onCycleTheme}
              title={`Theme: ${themeMode} (click to switch)`}
              aria-label={`Theme: ${themeMode}`}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
            >
              <ThemeIcon className="w-3.5 h-3.5" />
              <span className="hidden sm:inline capitalize">{themeMode}</span>
            </button>

            <button
              type="button"
              onClick={onLogout}
              title="Sign out"
              aria-label="Sign out"
              className="inline-flex items-center gap-1 px-2 py-1 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-loss)] hover:border-[var(--cv-loss)]/50"
            >
              <LogOut className="w-3.5 h-3.5" />
            </button>
          </div>

          {loading && (
            <div
              aria-hidden="true"
              className="absolute inset-x-0 bottom-0 h-[2px] bg-[var(--cv-accent)] animate-pulse"
            />
          )}
        </div>
        {sampleMode && (
          <div
            role="status"
            aria-label="Sample data"
            className="px-3 sm:px-6 py-1.5 border-t border-[var(--cv-gold)]/50 bg-[var(--cv-gold-soft)] text-[12px] text-[var(--cv-ink)] flex items-center justify-between gap-2"
          >
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <span className="inline-flex shrink-0 items-center px-2 py-0.5 rounded-full bg-[var(--cv-gold)] text-[var(--cv-surface)] text-[10.5px] font-semibold uppercase tracking-wider">
                Sample data
              </span>
              <span className="hidden sm:inline text-[var(--cv-ink-muted)]">
                Made-up numbers in a separate database. Your real ledger is unchanged; feeds and
                scheduled jobs do not run.
              </span>
              <span className="sm:hidden truncate text-[11.5px] text-[var(--cv-ink-muted)]">
                Made-up numbers · your real ledger is unchanged
              </span>
            </div>
            <button
              type="button"
              title="Leave sample data and delete the sample database"
              onClick={() => void onLeaveSample?.()}
              className="shrink-0 px-2.5 py-0.5 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] text-[12px] font-semibold hover:border-[var(--cv-accent)]"
            >
              Leave
            </button>
          </div>
        )}
        </header>

        {/* Mobile Asset Bucket Strip (<640px) when in portfolio scope */}
        {showScopeBar && (
          <section
            aria-label="Asset type filter"
            className="sm:hidden px-3 py-1.5 border-b border-[var(--cv-rule)] bg-[var(--cv-surface)] overflow-x-auto"
          >
            <div
              className="inline-flex items-center gap-1"
              role="group"
              aria-label="Asset type filter"
            >
              {BUCKETS.map((b) => (
                <button
                  key={b.id}
                  type="button"
                  aria-pressed={selectedBucket === b.id}
                  onClick={() => onSelectBucket(b.id)}
                  className={`px-2.5 py-1 text-[12px] rounded-[5px] whitespace-nowrap ${
                    selectedBucket === b.id
                      ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                      : "border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink-muted)]"
                  }`}
                >
                  {b.label}
                </button>
              ))}
            </div>
          </section>
        )}

        <div className="flex-1 flex min-w-0">
          <main className="flex-1 min-w-0 p-4 sm:p-6 pb-24 md:pb-8 max-w-[1600px]">
            {children}
          </main>
          {rightPanel}
        </div>
      </div>

      {/* Mobile Bottom Tab Bar (<768px) */}
      <nav
        aria-label="Mobile navigation"
        className="md:hidden fixed bottom-0 inset-x-0 z-20 bg-[var(--cv-surface-raised)] border-t border-[var(--cv-rule-strong)] flex items-center justify-around h-14 px-0.5"
      >
        {mobilePrimaryTabs.map((tabId) => {
          const item = FLAT_NAV.find((n) => n.id === tabId)!;
          const Icon = item.icon;
          const active = activeTab === item.id;
          const badge = badges[item.id];
          return (
            <button
              key={item.id}
              type="button"
              title={
                badge && badge.count > 0
                  ? `${item.label} — ${badge.count} item${badge.count === 1 ? "" : "s"} need attention`
                  : item.label
              }
              onClick={() => {
                onSelectTab(item.id);
                setMoreOpen(false);
              }}
              className={`relative flex-1 min-w-0 flex flex-col items-center justify-center gap-0.5 px-1 py-1 text-[11px] ${
                active ? "text-[var(--cv-accent)] font-semibold" : "text-[var(--cv-ink-muted)]"
              }`}
            >
              <span className="inline-flex items-center justify-center" aria-hidden="true">
                <Icon className="w-4 h-4 shrink-0" />
              </span>
              <span className="truncate max-w-full">{item.shortLabel}</span>
              {badge && badge.count > 0 && (
                <>
                  <span
                    className={`absolute top-0.5 right-1 inline-flex items-center justify-center min-w-[15px] h-[15px] px-1 rounded-full text-[9px] leading-none font-semibold ${
                      badge.tone === "warning"
                        ? "bg-[var(--cv-warning)] text-[var(--cv-warning-ink)]"
                        : "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)]"
                    }`}
                  >
                    {badge.count > 99 ? "99+" : badge.count}
                  </span>
                  <span className="sr-only">
                    {" "}item{badge.count === 1 ? "" : "s"} need attention
                  </span>
                </>
              )}
            </button>
          );
        })}
        <div className="relative">
          <button
            ref={moreButtonRef}
            type="button"
            aria-haspopup="menu"
            aria-expanded={moreOpen}
            onClick={() => setMoreOpen((v) => !v)}
            className={`flex flex-col items-center justify-center gap-0.5 px-2 py-1 text-[11px] ${
              mobileMoreTabs.includes(activeTab)
                ? "text-[var(--cv-accent)] font-semibold"
                : "text-[var(--cv-ink-muted)]"
            }`}
          >
            <MoreHorizontal className="w-4 h-4" />
            <span>More</span>
          </button>
          {moreOpen && (
            <div
              ref={moreMenuRef}
              role="menu"
              aria-label="More screens"
              className="absolute bottom-14 right-0 w-48 rounded-[10px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] shadow-[var(--cv-shadow-raised)] p-1.5"
            >
              {mobileMoreTabs.map((tabId) => {
                const item = FLAT_NAV.find((n) => n.id === tabId)!;
                const Icon = item.icon;
                const active = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      onSelectTab(item.id);
                      setMoreOpen(false);
                    }}
                    className={`w-full flex items-center gap-2 px-3 py-2 text-[13px] rounded-[6px] ${
                      active
                        ? "bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] font-semibold"
                        : "hover:bg-[var(--cv-surface-sunken)]"
                    }`}
                  >
                    <Icon className="w-4 h-4" />
                    <span>{item.label}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </nav>
    </div>
  );
};
