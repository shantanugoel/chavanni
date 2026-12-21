import React, { useRef } from "react";
import { panOptionLabel } from "../../lib/pan";
import { BrandMark } from "../common/BrandMark";
import { MobileNav } from "./MobileNav";
import { navItem, type NavBadges, type NavTab } from "./navigation";
import { SampleBanner } from "./SampleBanner";
import { Sidebar } from "./Sidebar";
import { Badge } from "../ui/Badge";
import { Button, buttonClass } from "../ui/Button";
import { Select } from "../ui/Field";
import { SegmentedControl } from "../ui/SegmentedControl";
import {
  EyeIcon,
  EyeOffIcon,
  LogOutIcon,
  MonitorIcon,
  MoonIcon,
  RefreshIcon,
  SearchIcon,
  SunIcon,
} from "../ui/icons";
import { useSpinDelay } from "../../hooks/useSpinDelay";

export type { NavBadge, NavTab } from "./navigation";

export type ThemeMode = "system" | "light" | "dark";

export interface PanOption {
  pan: string;
  /** Opaque id: the value used for the scope and in URLs, never the PAN. */
  pan_id: string;
  label: string;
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
  badges?: NavBadges;
  loading?: boolean;
  rightPanel?: React.ReactNode;
  children: React.ReactNode;
}

const BUCKETS = [
  { value: "all", label: "All" },
  { value: "mutual_funds", label: "MFs" },
  { value: "stocks", label: "Stocks" },
  { value: "etfs", label: "ETFs" },
  { value: "nps", label: "NPS" },
  { value: "fixed_gold", label: "Fixed/Gold" },
];

const SCOPE_TABS = new Set<NavTab>(["overview", "holdings", "health", "tax", "reconcile", "overlap"]);

const THEME_ICONS = { system: MonitorIcon, light: SunIcon, dark: MoonIcon };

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
  const ThemeIcon = THEME_ICONS[themeMode];
  const mainRef = useRef<HTMLElement | null>(null);
  const showLoading = useSpinDelay(loading);
  const showScopeBar = SCOPE_TABS.has(activeTab);

  return (
    <div className="flex min-h-dvh bg-page text-ink">
      {/* The URL hash is the app's route, so this moves focus itself instead of following a link. */}
      <a
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          mainRef.current?.focus();
        }}
        className={buttonClass(
          { variant: "primary", size: "md" },
          "sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-2 focus:z-dialog focus:px-3.5"
        )}
      >
        Skip to content
      </a>
      <Sidebar
        activeTab={activeTab}
        badges={badges}
        onSelectTab={onSelectTab}
        onOpenCommandPalette={onOpenCommandPalette}
        onOpenShortcuts={onOpenShortcuts}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-header bg-page pt-[env(safe-area-inset-top,0px)]">
          <div className="relative flex h-header items-center justify-between gap-2 px-3 sm:px-4">
            <div className="flex min-w-0 flex-1 items-center gap-2.5">
              <div className="shrink-0 md:hidden">
                <BrandMark size={26} />
              </div>

              {showScopeBar ? (
                <>
                  <Select
                    aria-label="PAN scope"
                    value={selectedPan}
                    onChange={(e) => onSelectPan(e.target.value)}
                    fieldSize="sm"
                    className="w-full min-w-0 max-w-[170px] sm:w-auto sm:max-w-none"
                  >
                    <option value="">Family (All PANs)</option>
                    {pans.map((p) => (
                      <option key={p.pan_id} value={p.pan_id}>
                        {panOptionLabel(p)}
                      </option>
                    ))}
                  </Select>
                  <div className="hidden shrink-0 sm:block">
                    <SegmentedControl
                      ariaLabel="Asset type"
                      value={selectedBucket}
                      onChange={onSelectBucket}
                      options={BUCKETS}
                    />
                  </div>
                </>
              ) : (
                <div className="flex items-center gap-1.5 text-sm font-medium text-ink">
                  <span>{navItem(activeTab).label}</span>
                  <span className="hidden font-normal text-ink-muted sm:inline">· Household-wide</span>
                </div>
              )}
            </div>

            {/* The badge floats beside the buttons, so its coming and going moves nothing. */}
            <div className="relative flex shrink-0 items-center gap-1 sm:gap-2">
              {showLoading && (
                <span
                  role="status"
                  aria-live="polite"
                  className="pointer-events-none absolute right-full top-1/2 mr-2 -translate-y-1/2"
                >
                  <Badge tone="accent">
                    <RefreshIcon className="size-3 animate-spin" aria-hidden="true" />
                    <span className="hidden sm:inline">Updating…</span>
                  </Badge>
                </span>
              )}
              <Button
                variant="ghost"
                onClick={onOpenCommandPalette}
                title="Quick jump & search (Ctrl/⌘K)"
                aria-label="Search ⌘K, open quick jump command palette"
                className="xl:hidden"
              >
                <SearchIcon className="size-4" aria-hidden="true" />
              </Button>
              <Button
                variant={privacy ? "dangerOutline" : "ghost"}
                onClick={onTogglePrivacy}
                title="Toggle privacy masking (shortcut: P)"
                aria-pressed={privacy}
              >
                {privacy ? <EyeOffIcon className="size-4" /> : <EyeIcon className="size-4" />}
                <span className="hidden sm:inline">{privacy ? "Masked" : "Privacy"}</span>
              </Button>
              <Button
                variant="ghost"
                onClick={onCycleTheme}
                title={`Theme: ${themeMode} (click to switch)`}
                aria-label={`Theme: ${themeMode}`}
              >
                <ThemeIcon className="size-4" />
                <span className="hidden capitalize sm:inline">{themeMode}</span>
              </Button>
              <Button variant="ghost" onClick={onLogout} title="Sign out" aria-label="Sign out">
                <LogOutIcon className="size-4" />
              </Button>
            </div>

            {showLoading && (
              <div
                aria-hidden="true"
                className="absolute inset-x-0 bottom-0 h-0.5 bg-brand"
              />
            )}
          </div>
          {sampleMode && <SampleBanner onLeave={onLeaveSample} />}
        </header>

        {showScopeBar && (
          <section
            aria-label="Asset type filter"
            className="bg-page px-3 pb-2 sm:hidden"
          >
            <SegmentedControl
              ariaLabel="Asset type filter"
              value={selectedBucket}
              onChange={onSelectBucket}
              options={BUCKETS}
            />
          </section>
        )}

        <div className="flex min-w-0 flex-1">
          <main
            id="main-content"
            ref={mainRef}
            tabIndex={-1}
            className="outline-hidden min-w-0 flex-1 rounded-t-lg border-t border-rule bg-surface p-4 pb-[calc(6rem+env(safe-area-inset-bottom,0px))] sm:p-6 md:mb-2 md:mr-2 md:rounded-xl md:border md:pb-8"
          >
            <div className="mx-auto max-w-[1480px]">{children}</div>
          </main>
          {rightPanel}
        </div>
      </div>

      <MobileNav activeTab={activeTab} badges={badges} onSelectTab={onSelectTab} />
    </div>
  );
};
