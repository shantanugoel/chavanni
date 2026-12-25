import { describe, expect, it } from "vitest";
import { CRON_PRESETS, cronScheduleLabel, jobScheduleText } from "./cron";
import {
  attentionCountLabel,
  completeHoldingsLabel,
  createLatestOnly,
  formatHealthPct,
  groupHealthItems,
  unpricedHoldingsLabel,
} from "./dataHealth";
import { qualityBadgeAriaLabel } from "./quality";
import {
  unmatchedBadgeLabel,
  unmatchedDisposalNoun,
  unmatchedSectionTitle,
  unmatchedUnitVerb,
} from "./unmatched";

describe("cron schedule helpers", () => {
  it("formats presets, custom crons, and paused jobs in IST", () => {
    expect(CRON_PRESETS.some((p) => p.value === "45 23 * * 1-5")).toBe(true);
    expect(cronScheduleLabel("45 23 * * 1-5")).toBe("Weekdays 23:45 IST");
    expect(cronScheduleLabel("0 19 * * 1-5")).toBe("Weekdays 19:00 IST");
    expect(cronScheduleLabel("15 22 * * 1-5")).toBe("Cron 15 22 * * 1-5 IST");
    expect(jobScheduleText(true, "30 23 * * *")).toBe("Daily 23:30 IST");
    expect(jobScheduleText(false, "30 23 * * *")).toBe("Paused · Daily 23:30 IST");
  });
});

describe("unmatched disposal helpers", () => {
  it("distinguishes transfers, sales, and mixed disposals", () => {
    expect(unmatchedDisposalNoun([{ event_type: "TRANSFER_OUT" }])).toBe("transfer");
    expect(unmatchedDisposalNoun([{ event_type: "SELL" }])).toBe("sale");
    expect(
      unmatchedDisposalNoun([{ event_type: "SELL" }, { event_type: "TRANSFER_OUT" }])
    ).toBe("disposal");
    expect(unmatchedBadgeLabel([{ event_type: "TRANSFER_OUT" }])).toBe("1 unmatched transfer");
    expect(
      unmatchedBadgeLabel([{ event_type: "TRANSFER_OUT" }, { event_type: "TRANSFER_OUT" }])
    ).toBe("2 unmatched transfers");
    expect(unmatchedBadgeLabel([{ event_type: "SELL" }])).toBe("1 unmatched sale");
    expect(
      unmatchedBadgeLabel([{ event_type: "SELL" }, { event_type: "TRANSFER_OUT" }])
    ).toBe("2 unmatched disposals");
    expect(unmatchedSectionTitle([{ event_type: "TRANSFER_OUT" }])).toBe(
      "Transfers with no matching purchase"
    );
    expect(unmatchedSectionTitle([{ event_type: "SELL" }])).toBe(
      "Sales with no matching purchase"
    );
    expect(unmatchedUnitVerb([{ event_type: "TRANSFER_OUT" }])).toBe("transferred");
    expect(unmatchedUnitVerb([{ event_type: "SELL" }])).toBe("sold");
  });
});

describe("quality and data health helpers", () => {
  it("builds aria labels and groups unknown future health reasons in value order", () => {
    const quality = { state: "incomplete", label: "Incomplete", reasons: [] };
    expect(qualityBadgeAriaLabel("Net worth", quality)).toBe("Explain Net worth: Incomplete");
    expect(qualityBadgeAriaLabel("Tax", quality)).toBe("Explain Tax: Incomplete");

    const grouped = groupHealthItems([
      { key: "b", code: "future_reason", label: "Future reason", explanation: "Future help.", subject: "Big", value: "500.00" },
      { key: "a", code: "cost_unknown", label: "Cost unknown", explanation: "Enter cost.", subject: "Small", value: "100.00" },
      { key: "c", code: "future_reason", label: "Future reason", explanation: "Future help.", subject: "Unknown", value: null },
    ]);
    expect(grouped).toHaveLength(2);
    expect(grouped[0]).toMatchObject({ code: "future_reason", explanation: "Future help." });
    expect(grouped[0].items).toHaveLength(2);
    expect(grouped[1].code).toBe("cost_unknown");

    expect(formatHealthPct("92.0")).toBe("92%");
    expect(formatHealthPct("87.7")).toBe("87.7%");
    expect(formatHealthPct(null)).toBeNull();
    expect(attentionCountLabel(1)).toBe("1 thing needs attention");
    expect(attentionCountLabel(3)).toBe("3 things need attention");
    expect(unpricedHoldingsLabel(0)).toBe(
      "All holdings have a price and are included in this percentage."
    );
    expect(unpricedHoldingsLabel(1)).toBe(
      "1 holding has no price and is not counted in this percentage."
    );
    expect(completeHoldingsLabel(1, 3)).toBe("1 of 3 priced holdings has complete data.");
    expect(completeHoldingsLabel(3, 3)).toBe("All 3 priced holdings have complete data.");
    expect(completeHoldingsLabel(1, 1)).toBe("The 1 priced holding has complete data.");
    expect(completeHoldingsLabel(0, 2)).toBe("None of the 2 priced holdings have complete data.");
  });

  it("applies only the newest response in createLatestOnly even when out of order or cancelled", async () => {
    const shown: string[] = [];
    const latest = createLatestOnly<string>((v) => shown.push(v));
    let resolveFirst!: (v: string) => void;
    let resolveSecond!: (v: string) => void;
    const first = latest.accept(new Promise((r) => { resolveFirst = r; }));
    const second = latest.accept(new Promise((r) => { resolveSecond = r; }));
    resolveSecond("Person B");
    await second;
    resolveFirst("Family");
    await first;
    expect(shown).toEqual(["Person B"]);

    let resolveStale!: (v: string) => void;
    const stale = latest.accept(new Promise((r) => { resolveStale = r; }));
    latest.cancel();
    resolveStale("Stale after cancel");
    expect(await stale).toBeNull();
    expect(shown).toEqual(["Person B"]);
    expect(await latest.accept(Promise.resolve("Newest"))).toBe("Newest");
    expect(shown).toEqual(["Person B", "Newest"]);
  });
});
