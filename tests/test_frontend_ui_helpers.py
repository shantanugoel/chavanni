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
