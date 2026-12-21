import React, { useEffect, useRef, useState } from "react";
import { cx } from "../ui/cx";
import {
  attentionText,
  badgeCountText,
  navItem,
  navTitle,
  type NavBadges,
  type NavTab,
} from "./navigation";
import { MoreIcon } from "../ui/icons";

const PRIMARY_TABS: readonly NavTab[] = ["overview", "holdings", "health", "tax", "inbox"];
const MORE_TABS: readonly NavTab[] = ["reconcile", "overlap", "settings"];

const tabClass = (active: boolean) =>
  cx(
    "relative flex min-w-0 flex-col items-center justify-center gap-0.5 rounded-sm px-1 py-1 text-2xs active:bg-hover",
    active ? "font-medium text-accent" : "text-ink-muted"
  );

export const MobileNav: React.FC<{
  activeTab: NavTab;
  badges: NavBadges;
  onSelectTab: (tab: NavTab) => void;
}> = ({ activeTab, badges, onSelectTab }) => {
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

  const select = (tab: NavTab) => {
    onSelectTab(tab);
    setMoreOpen(false);
  };

  return (
    <nav
      aria-label="Mobile navigation"
      className="fixed inset-x-0 bottom-0 z-nav flex min-h-14 items-center justify-around gap-1 border-t border-rule-strong bg-surface-raised px-[max(2px,env(safe-area-inset-left,0px))] pb-[env(safe-area-inset-bottom,0px)] md:hidden"
    >
      {PRIMARY_TABS.map((id) => {
        const item = navItem(id);
        const Icon = item.icon;
        const active = activeTab === id;
        const badge = badges[id];
        return (
          <button
            key={id}
            type="button"
            title={navTitle(item, badge)}
            aria-current={active ? "page" : undefined}
            onClick={() => select(id)}
            className={cx(tabClass(active), "flex-1")}
          >
            <Icon className="size-[18px] shrink-0" aria-hidden="true" />
            <span className="max-w-full truncate">{item.shortLabel}</span>
            {badge && badge.count > 0 && (
              <>
                <span
                  className={cx(
                    "absolute right-1 top-0 inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-2xs font-medium leading-none",
                    badge.tone === "warning"
                      ? "bg-warning text-warning-ink"
                      : "bg-accent text-accent-ink"
                  )}
                >
                  {badgeCountText(badge.count)}
                </span>
                <span className="sr-only"> {attentionText(badge.count)}</span>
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
          className={cx(tabClass(MORE_TABS.includes(activeTab)), "px-2")}
        >
          <MoreIcon className="size-[18px]" aria-hidden="true" />
          <span>More</span>
        </button>
        {moreOpen && (
          <div
            ref={moreMenuRef}
            role="menu"
            aria-label="More screens"
            className="absolute bottom-14 right-0 w-48 rounded-md border border-rule bg-surface-raised p-1 shadow-raised"
          >
            {MORE_TABS.map((id) => {
              const item = navItem(id);
              const Icon = item.icon;
              return (
                <button
                  key={id}
                  type="button"
                  role="menuitem"
                  onClick={() => select(id)}
                  className={cx(
                    "flex w-full items-center gap-2.5 rounded-xs px-2.5 py-2 text-sm",
                    activeTab === id ? "bg-selected font-medium text-ink" : "text-ink-body hover:bg-hover"
                  )}
                >
                  <Icon className="size-4" aria-hidden="true" />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </nav>
  );
};
