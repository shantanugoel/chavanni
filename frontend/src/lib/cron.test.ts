import { expect, it } from "vitest";
import { CRON_PRESETS } from "./cron";

it("offers each preset schedule under the time it runs", () => {
  expect(CRON_PRESETS.map((p) => [p.value, p.label])).toEqual([
    ["30 3 * * *", "Daily 03:30 IST"],
    ["30 23 * * *", "Daily 23:30 IST"],
    ["0 19 * * 1-5", "Weekdays 19:00 IST"],
    ["45 23 * * 1-5", "Weekdays 23:45 IST"],
    ["0 */6 * * *", "Every 6 hours"],
    ["0 4 * * 0", "Weekly Sun 04:00 IST"],
    ["0 6 15 * *", "Monthly 15th 06:00 IST"],
  ]);
});
