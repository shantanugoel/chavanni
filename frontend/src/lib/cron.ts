/** Schedule labels shared by Settings presets and the Inbox Auto-sync cards (#70). */

export interface CronPreset {
  label: string;
  value: string;
}

export const CRON_PRESETS: CronPreset[] = [
  { label: "Daily 03:30 IST", value: "30 3 * * *" },
  { label: "Daily 23:30 IST", value: "30 23 * * *" },
  { label: "Weekdays 19:00 IST", value: "0 19 * * 1-5" },
  { label: "Weekdays 23:45 IST", value: "45 23 * * 1-5" },
  { label: "Every 6 hours", value: "0 */6 * * *" },
  { label: "Weekly Sun 04:00 IST", value: "0 4 * * 0" },
  { label: "Monthly 15th 06:00 IST", value: "0 6 15 * *" },
];

export function cronScheduleLabel(cron: string): string {
  const normalized = cron.trim().replace(/\s+/g, " ");
  const preset = CRON_PRESETS.find((p) => p.value === normalized);
  if (preset) return preset.label;
  return `Cron ${normalized || "(unset)"} IST`;
}

export function jobScheduleText(enabled: boolean, cron: string): string {
  const label = cronScheduleLabel(cron);
  return enabled ? label : `Paused · ${label}`;
}
