import {
  ActivityIcon,
  DashboardIcon,
  InboxIcon,
  LayersIcon,
  PieChartIcon,
  SettingsIcon,
  TaxIcon,
  TransferIcon,
  type IconComponent,
} from "../ui/icons";

export type NavTab =
  | "overview"
  | "holdings"
  | "health"
  | "tax"
  | "inbox"
  | "reconcile"
  | "overlap"
  | "settings";

export interface NavBadge {
  count: number;
  tone: "warning" | "info";
}

export type NavBadges = Partial<Record<NavTab, NavBadge>>;

export interface NavItem {
  id: NavTab;
  label: string;
  /** Used under the icon on phones. */
  shortLabel: string;
  icon: IconComponent;
}

export const NAV_GROUPS: ReadonlyArray<{ title: string; items: readonly NavItem[] }> = [
  {
    title: "Portfolio",
    items: [
      { id: "overview", label: "Summary", shortLabel: "Summary", icon: DashboardIcon },
      { id: "holdings", label: "Holdings", shortLabel: "Holdings", icon: LayersIcon },
      { id: "health", label: "Quality", shortLabel: "Quality", icon: ActivityIcon },
      { id: "overlap", label: "Look-through", shortLabel: "Look", icon: PieChartIcon },
    ],
  },
  {
    title: "Operations",
    items: [
      { id: "inbox", label: "Imports", shortLabel: "Imports", icon: InboxIcon },
      { id: "reconcile", label: "Reconcile", shortLabel: "Reconcile", icon: TransferIcon },
    ],
  },
  {
    title: "Tax & System",
    items: [
      { id: "tax", label: "Tax", shortLabel: "Tax", icon: TaxIcon },
      { id: "settings", label: "Settings", shortLabel: "Settings", icon: SettingsIcon },
    ],
  },
];

const NAV_ITEMS = new Map(NAV_GROUPS.flatMap((g) => g.items).map((item) => [item.id, item]));

export const navItem = (id: NavTab): NavItem => NAV_ITEMS.get(id)!;

export const badgeCountText = (count: number): string => (count > 99 ? "99+" : String(count));

export const attentionText = (count: number): string =>
  `item${count === 1 ? "" : "s"} need attention`;

export function navTitle(item: NavItem, badge?: NavBadge): string {
  return badge && badge.count > 0
    ? `${item.label} — ${badge.count} ${attentionText(badge.count)}`
    : item.label;
}
