"""Frontend event-edit helpers stay aligned with the API validation (issue #74).

Node 24 strips TypeScript types, so the pure helpers in frontend/src/lib can be exercised directly.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import assert from "node:assert/strict";
import {
  changedEventFields,
  derivedAmountHint,
  derivedPriceHint,
  eventEditHint,
  eventEditSavedMessage,
  eventFormValues,
  rupeesInput,
} from "./frontend/src/lib/eventEdit.ts";

// Valid grouping is normalized to the plain decimal the API expects.
assert.equal(rupeesInput("1,20,000.50"), "120000.50");
assert.equal(rupeesInput("₹ 1,20,000.50"), "120000.50");
assert.equal(rupeesInput(" ₹120000.50 "), "120000.50");
assert.equal(rupeesInput("120000.50"), "120000.50");
assert.equal(rupeesInput("120,000.50"), "120000.50");

// Anything else is sent as typed so the API returns the exact message the form shows.
for (const raw of ["NaN", "nan", "Infinity", "-Infinity", "-5", "1e5", "1E+5", "12,34", "abc", "", "₹"]) {
  const expected = raw.trim().replace(/^₹\s*/, "");
  assert.equal(rupeesInput(raw), expected, raw);
}

const original = eventFormValues({
  event_type: "BUY",
  trade_date: "2026-04-10",
  quantity: "10.0000",
  price: "1800.00",
  amount: "18000.00",
  fees: "0.00",
});
assert.deepEqual(changedEventFields(original, original), {});
// A quantity-only edit sends only quantity, so the API recomputes the price from the amount.
assert.deepEqual(changedEventFields(original, { ...original, quantity: "15" }), { quantity: "15" });
assert.deepEqual(changedEventFields(original, { ...original, amount: "27000.00" }), {
  amount: "27000.00",
});
assert.deepEqual(
  changedEventFields(original, { ...original, trade_date: "2026-04-11", fees: "25.00" }),
  { trade_date: "2026-04-11", fees: "25.00" }
);

// Quantity-only edit previews the derived price (and price-only previews the derived amount).
const lt = eventFormValues({
  event_type: "BUY",
  trade_date: "2025-01-10",
  quantity: "300.0000",
  price: "2790.00",
  amount: "837000.00",
  fees: "418.00",
});
assert.equal(
  eventEditHint(lt, { ...lt, quantity: "150" }),
  "Price will become ₹5,580.00"
);
assert.equal(
  eventEditHint(lt, { ...lt, price: "3000" }),
  "Amount will become ₹9,00,000.00"
);
assert.equal(
  eventEditHint(lt, { ...lt, quantity: "100", price: "3000" }),
  "Amount will become ₹3,00,000.00"
);
assert.equal(eventEditHint(lt, lt), null);
assert.equal(derivedPriceHint("1,20,000", "10"), "Price will become ₹12,000.00");
assert.equal(derivedAmountHint("10", "1,20,000"), "Amount will become ₹12,00,000.00");
assert.equal(derivedPriceHint("1e5", "10"), null);
assert.equal(derivedPriceHint("1000", "0"), null);

// Numerically equal edits are no-ops, matching the API's Decimal comparison.
assert.deepEqual(changedEventFields(lt, { ...lt, price: "2790.0000" }), {});
assert.deepEqual(changedEventFields(lt, { ...lt, quantity: "300.0000" }), {});
assert.deepEqual(changedEventFields(lt, { ...lt, price: "2790.00001" }), {
  price: "2790.00001",
});
// Bounds are not normalized away: an invalid formatting is still sent and validated.
assert.deepEqual(changedEventFields(lt, { ...lt, amount: "837000.000000000" }), {
  amount: "837000.000000000",
});

// The Edit Transaction live hint uses the API's strict plain-decimal rules.
assert.equal(
  eventEditHint(lt, { ...lt, amount: "1,20,000" }),
  "Write the amount without commas, e.g. 120000.50."
);
assert.equal(
  eventEditHint(lt, { ...lt, price: "1e5" }),
  "Write the price in plain decimal notation, e.g. 120000.50, not an exponent."
);
assert.equal(
  eventEditHint(lt, { ...lt, quantity: "NaN" }),
  "The quantity must be a finite number."
);
assert.equal(
  eventEditHint(lt, { ...lt, amount: "1000000000000000" }),
  "The amount can have at most 15 digits before the decimal point."
);
assert.equal(
  eventEditHint(lt, { ...lt, amount: "1.123456789" }),
  "The amount can have at most 8 decimal places."
);
assert.equal(
  eventEditHint(lt, { ...lt, amount: "1000.01" }),
  "Price will become ₹3.33"
);

// A save that changes nothing says so instead of claiming an update.
assert.equal(eventEditSavedMessage(lt, lt, 7, "Larsen & Toubro Ltd"), "No changes");
assert.equal(
  eventEditSavedMessage(lt, { ...lt, price: "2790.0000" }, 7, "Larsen & Toubro Ltd"),
  "No changes"
);
assert.equal(
  eventEditSavedMessage(lt, { ...lt, fees: "10" }, 7, "Larsen & Toubro Ltd"),
  "Updated transaction #7 (Larsen & Toubro Ltd)."
);
"""


def test_frontend_event_edit_helpers() -> None:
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
