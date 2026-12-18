"""Frontend wording/schedule helpers stay aligned with the scheduler and Holdings UI."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import assert from "node:assert/strict";
import {
  CRON_PRESETS,
  cronScheduleLabel,
  jobScheduleText,
} from "./frontend/src/lib/cron.ts";
import {
  costQualityReasons,
  unmatchedBadgeLabel,
  unmatchedDisposalNoun,
  unmatchedSectionTitle,
  unmatchedUnitVerb,
} from "./frontend/src/lib/unmatched.ts";
import { holdingTotals } from "./frontend/src/lib/holdingsTotals.ts";
import {
  maskQualityText,
  qualityExplanation,
  qualityBadgeAriaLabel,
} from "./frontend/src/lib/quality.ts";
import {
  attentionCountLabel,
  completeHoldingsLabel,
  createLatestOnly,
  formatHealthPct,
  groupHealthItems,
  healthItemValueUnknownText,
  unpricedHoldingsLabel,
} from "./frontend/src/lib/dataHealth.ts";

assert.ok(CRON_PRESETS.some((p) => p.value === "45 23 * * 1-5"));
assert.equal(cronScheduleLabel("45 23 * * 1-5"), "Weekdays 23:45 IST");
assert.equal(cronScheduleLabel("0 19 * * 1-5"), "Weekdays 19:00 IST");
assert.equal(cronScheduleLabel("15 22 * * 1-5"), "Cron 15 22 * * 1-5 IST");
assert.equal(jobScheduleText(true, "30 23 * * *"), "Daily 23:30 IST");
assert.equal(jobScheduleText(false, "30 23 * * *"), "Paused · Daily 23:30 IST");

assert.equal(unmatchedDisposalNoun([{ event_type: "TRANSFER_OUT" }]), "transfer");
assert.equal(unmatchedDisposalNoun([{ event_type: "SELL" }]), "sale");
assert.equal(
  unmatchedDisposalNoun([{ event_type: "SELL" }, { event_type: "TRANSFER_OUT" }]),
  "disposal"
);
assert.equal(unmatchedBadgeLabel([{ event_type: "TRANSFER_OUT" }]), "1 unmatched transfer");
assert.equal(
  unmatchedBadgeLabel([{ event_type: "TRANSFER_OUT" }, { event_type: "TRANSFER_OUT" }]),
  "2 unmatched transfers"
);
assert.equal(unmatchedBadgeLabel([{ event_type: "SELL" }]), "1 unmatched sale");
assert.equal(
  unmatchedBadgeLabel([{ event_type: "SELL" }, { event_type: "TRANSFER_OUT" }]),
  "2 unmatched disposals"
);
assert.equal(
  unmatchedSectionTitle([{ event_type: "TRANSFER_OUT" }]),
  "Transfers with no matching purchase"
);
assert.equal(
  unmatchedSectionTitle([{ event_type: "SELL" }]),
  "Sales with no matching purchase"
);
assert.equal(unmatchedUnitVerb([{ event_type: "TRANSFER_OUT" }]), "transferred");
assert.equal(unmatchedUnitVerb([{ event_type: "SELL" }]), "sold");

assert.deepEqual(
  costQualityReasons(["cost_unknown", "unmatched_disposal"], "No earlier purchase"),
  { reasons: ["cost_unknown"], note: null }
);
assert.deepEqual(
  costQualityReasons(["purchase_date_unknown"], "No date"),
  { reasons: ["purchase_date_unknown"], note: "No date" }
);
assert.deepEqual(costQualityReasons(null, null), { reasons: [], note: null });

// Holdings totals follow portfolio_totals(): priced + known cost only; unpriced counts once.
assert.deepEqual(
  holdingTotals([
    { cost_basis: "1000.00", market_value: "1200.00" },
    { cost_basis: "500.00", market_value: null },
  ]),
  {
    netWorth: 1200,
    invested: 1000,
    gain: 200,
    gainPct: 20,
    costUnknownCount: 0,
    costUnknownValue: null,
    unpricedCount: 1,
  }
);
assert.deepEqual(
  holdingTotals([
    { cost_basis: "1000.00", market_value: "1200.00" },
    { cost_basis: null, market_value: "800.00" },
    { cost_basis: null, market_value: null },
  ]),
  {
    netWorth: 2000,
    invested: 1000,
    gain: 200,
    gainPct: 20,
    costUnknownCount: 1,
    costUnknownValue: 800,
    unpricedCount: 1,
  }
);
assert.deepEqual(
  holdingTotals([{ cost_basis: null, market_value: null }]),
  {
    netWorth: null,
    invested: null,
    gain: null,
    gainPct: null,
    costUnknownCount: 0,
    costUnknownValue: null,
    unpricedCount: 1,
  }
);
assert.deepEqual(holdingTotals([]), {
  netWorth: 0,
  invested: 0,
  gain: null,
  gainPct: null,
  costUnknownCount: 0,
  costUnknownValue: null,
  unpricedCount: 0,
});

// Privacy mode hides every rupee amount in a quality badge, including for screen readers.
const quality = {
  state: "incomplete",
  label: "Incomplete",
  note: "Incomplete — leaves something out. Cost unknown: 1 item, affected value ₹391,600.00.",
  link_path: "/holdings",
  link_label: "Enter cost & date",
  reasons: [
    {
      code: "cost_unknown",
      label: "Cost unknown",
      note: "The statement lists the units but not what was paid. 1 item affected; affected value ₹391,600.00. The total is ₹1,483,600.00.",
      count: 1,
      value: "391600.00",
      value_unknown: false,
      link_path: "/holdings",
      link_label: "Enter cost & date",
    },
  ],
};
assert.equal(maskQualityText("affected value ₹391,600.00", true), "affected value ₹••••");
assert.equal(maskQualityText("affected value ₹391,600.00", false), "affected value ₹391,600.00");
const hidden = qualityExplanation(quality, true);
assert.ok(!hidden.includes("391,600") && !hidden.includes("1,483,600"), hidden);
assert.ok(hidden.includes("₹••••"), hidden);
assert.equal(
  qualityExplanation(quality, false),
  `Cost unknown: ${quality.reasons[0].note}`
);
assert.ok(!qualityExplanation(quality, true).includes("391,600"));
assert.equal(qualityBadgeAriaLabel("Net worth", quality), "Explain Net worth: Incomplete");
assert.equal(qualityBadgeAriaLabel("Tax", quality), "Explain Tax: Incomplete");

// Data Health: a made-up future reason works without a page change; value order is kept.
const futureItems = [
  { key: "b", code: "future_reason", label: "Future reason", explanation: "What helps for the future reason.", subject: "Big", value: "500.00" },
  { key: "a", code: "cost_unknown", label: "Cost unknown", explanation: "Enter the cost.", subject: "Small", value: "100.00" },
  { key: "c", code: "future_reason", label: "Future reason", explanation: "What helps for the future reason.", subject: "Unknown", value: null },
];
const grouped = groupHealthItems(futureItems);
assert.equal(grouped.length, 2);
assert.equal(grouped[0].code, "future_reason");
assert.equal(grouped[0].items.length, 2);
assert.equal(grouped[0].explanation, "What helps for the future reason.");
assert.equal(grouped[1].code, "cost_unknown");
assert.equal(formatHealthPct("92.0"), "92%");
assert.equal(formatHealthPct("87.7"), "87.7%");
assert.equal(formatHealthPct(null), null);
assert.equal(attentionCountLabel(1), "1 thing needs attention");
assert.equal(attentionCountLabel(3), "3 things need attention");
assert.equal(unpricedHoldingsLabel(0), "All holdings have a price and are included in this percentage.");
assert.equal(unpricedHoldingsLabel(1), "1 holding has no price and is not counted in this percentage.");
assert.equal(healthItemValueUnknownText(), "Value not known");
assert.equal(completeHoldingsLabel(1, 3), "1 of 3 priced holdings has complete data.");
assert.equal(completeHoldingsLabel(3, 3), "All 3 priced holdings have complete data.");
assert.equal(completeHoldingsLabel(1, 1), "The 1 priced holding has complete data.");
assert.equal(completeHoldingsLabel(0, 2), "None of the 2 priced holdings have complete data.");

// Only the newest Data Health answer may be shown (two answers arriving out of order).
const shown = [];
const latest = createLatestOnly((v) => shown.push(v));
let resolveFirst;
let resolveSecond;
const first = latest.accept(new Promise((r) => { resolveFirst = r; }));
const second = latest.accept(new Promise((r) => { resolveSecond = r; }));
resolveSecond("Person B");
await second;
resolveFirst("Family");
await first;
assert.deepEqual(shown, ["Person B"]);
let resolveStale;
const stale = latest.accept(new Promise((r) => { resolveStale = r; }));
latest.cancel();
resolveStale("Stale after cancel");
assert.equal(await stale, null);
assert.deepEqual(shown, ["Person B"]);
assert.equal(await latest.accept(Promise.resolve("Newest")), "Newest");
assert.deepEqual(shown, ["Person B", "Newest"]);
"""


def test_frontend_ui_helpers() -> None:
    node = shutil.which("node")
    assert node is not None, "node is required to test the frontend helpers"
    version = subprocess.run(
        [node, "--version"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()
    match = re.match(r"v?(\d+)\.(\d+)", version)
    assert match is not None, f"could not parse node version from {version!r}"
    major, minor = int(match.group(1)), int(match.group(2))
    assert (major, minor) >= (22, 6), (
        f"Node 22.6 or newer is required to strip TypeScript types from the frontend helpers; "
        f"found {version}"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", SCRIPT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
