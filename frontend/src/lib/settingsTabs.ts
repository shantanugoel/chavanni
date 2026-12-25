export const SETTINGS_TABS = [
  "general",
  "family",
  "system",
  "extensions",
  "security",
  "mcp",
] as const;

export type SettingsSubTab = (typeof SETTINGS_TABS)[number];

export const DEFAULT_SETTINGS_TAB: SettingsSubTab = "general";

export function parseSettingsSubTab(value: string | null | undefined): SettingsSubTab | null {
  if (!value) return null;
  return (SETTINGS_TABS as readonly string[]).includes(value) ? (value as SettingsSubTab) : null;
}
