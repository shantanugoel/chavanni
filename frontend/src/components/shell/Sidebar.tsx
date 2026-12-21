import React from "react";
import { BrandMark } from "../common/BrandMark";
import {
  attentionText,
  badgeCountText,
  NAV_GROUPS,
  navTitle,
  type NavBadge,
  type NavBadges,
  type NavItem,
  type NavTab,
} from "./navigation";
import { cx } from "../ui/cx";
import { IconButton } from "../ui/IconButton";
import { ShortcutsIcon, SearchIcon } from "../ui/icons";

const SidebarItem: React.FC<{
  item: NavItem;
  active: boolean;
  badge?: NavBadge;
  onSelect: () => void;
}> = ({ item, active, badge, onSelect }) => {
  const Icon = item.icon;
  return (
    <button
      type="button"
      title={navTitle(item, badge)}
      aria-current={active ? "page" : undefined}
      onClick={onSelect}
      className={cx(
        "relative flex min-h-9 w-full [&>svg]:-translate-y-px items-center justify-center gap-2.5 rounded-sm border py-1.5 pl-2 pr-2.5 text-sm font-medium transition-colors duration-fast xl:justify-start",
        active
          ? "border-rule bg-surface-raised text-ink shadow-card active:bg-hover"
          : "border-transparent text-ink-muted hover:bg-selected hover:text-ink active:bg-track"
      )}
    >
      <Icon className={cx("size-4 shrink-0", active && "text-brand")} aria-hidden="true" />
      <span className="sr-only xl:not-sr-only xl:flex-1 xl:text-left">{item.label}</span>
      {badge && badge.count > 0 && (
        <>
          <span
            className={cx(
              "absolute -right-0.5 -top-0.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full border px-1 text-2xs xl:static",
              badge.tone === "warning"
                ? "border-warning/25 bg-warning-soft text-warning"
                : "border-accent/20 bg-accent-soft text-accent"
            )}
          >
            {badgeCountText(badge.count)}
          </span>
          <span className="sr-only"> {attentionText(badge.count)}</span>
        </>
      )}
    </button>
  );
};

/** Grouped navigation: full labels from 1280 px, icons only on tablets. */
export const Sidebar: React.FC<{
  activeTab: NavTab;
  badges: NavBadges;
  onSelectTab: (tab: NavTab) => void;
  onOpenCommandPalette: () => void;
  onOpenShortcuts: () => void;
}> = ({ activeTab, badges, onSelectTab, onOpenCommandPalette, onOpenShortcuts }) => (
  <aside
    aria-label="Left navigation rail"
    className="sticky top-0 hidden h-dvh shrink-0 flex-col bg-page md:flex md:w-16 xl:w-60"
  >
    <div className="flex h-header shrink-0 items-center justify-center gap-2.5 px-3 xl:justify-start xl:px-5">
      <BrandMark size={28} />
      <span className="hidden text-lg font-semibold text-ink xl:inline">Chavanni</span>
    </div>

    <nav className="flex-1 space-y-5 cv-scroll-y px-3 py-3" aria-label="Primary">
      {NAV_GROUPS.map((group) => (
        <div key={group.title} className="space-y-0.5">
          <p className="max-w-prose hidden px-2.5 pb-1 text-2xs font-medium text-ink-muted xl:block">
            {group.title}
          </p>
          {group.items.map((item) => (
            <SidebarItem
              key={item.id}
              item={item}
              active={activeTab === item.id}
              badge={badges[item.id]}
              onSelect={() => onSelectTab(item.id)}
            />
          ))}
        </div>
      ))}
    </nav>

    <div className="hidden items-center gap-2.5 p-3 xl:flex">
      <button
        type="button"
        onClick={onOpenCommandPalette}
        className="flex min-h-8 flex-1 items-center gap-2 active:bg-hover rounded-sm border border-rule-strong bg-surface-raised pl-2.5 pr-1.5 text-xs text-ink-muted transition-colors duration-fast hover:text-ink"
      >
        <SearchIcon className="size-3.5" aria-hidden="true" />
        <span className="flex-1 text-left">Quick jump</span>
        <kbd className="cv-kbd">⌘K</kbd>
      </button>
      <IconButton
        appearance="outline"
        size="md"
        onClick={onOpenShortcuts}
        title="Keyboard shortcuts (?)"
        aria-label="Keyboard shortcuts"
      >
        <ShortcutsIcon className="size-4" />
      </IconButton>
    </div>
  </aside>
);
