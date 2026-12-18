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
  buySellAmountsAgree,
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
// A numerically equal value is a no-op even with extra trailing zeros past 8 decimals (the
// API compares to the stored value before its decimal-place bound).
assert.deepEqual(changedEventFields(lt, { ...lt, amount: "837000.000000000" }), {});
// An actually different value with more than 8 decimals is still sent and validated.
assert.deepEqual(changedEventFields(lt, { ...lt, amount: "837000.000000001" }), {
  amount: "837000.000000001",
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

// BUY/SELL all-three tolerance uses the same fixed rule as the API.
const lt102 = eventFormValues({
  event_type: "BUY",
  trade_date: "2023-11-14",
  quantity: "70",
  price: "6180.00",
  amount: "432600.00",
  fees: "216.00",
});
const mismatch =
  "The amount doesn't match quantity × price. Change the quantity, price or amount so they agree.";
assert.equal(
  eventEditHint(lt102, { ...lt102, price: "6200.00", amount: "431000.00" }),
  mismatch
);
assert.equal(
  eventEditHint(lt102, { ...lt102, quantity: "1", price: "100000", amount: "50000" }),
  mismatch
);
assert.equal(
  eventEditHint(lt102, { ...lt102, quantity: "3", price: "0.00", amount: "1" }),
  "The price must be greater than zero when the amount is not zero."
);
assert.equal(buySellAmountsAgree("593.1520", "185.45", "110000.00"), true);
assert.equal(buySellAmountsAgree("10", "100", "1000.06"), true);
assert.equal(buySellAmountsAgree("10", "100", "1000.07"), false);
assert.equal(buySellAmountsAgree("1", "100000", "50000"), false);
assert.equal(
  eventEditHint(lt102, { ...lt102, quantity: "593.1520", price: "185.45", amount: "110000.00" }),
  null
);
assert.equal(
  eventEditHint(lt102, { ...lt102, quantity: "10", price: "100", amount: "1000.07" }),
  mismatch
);

// A CAS price stored with more than 8 decimals re-sent in an equivalent form is a no-op.
const cas = eventFormValues({
  event_type: "OPENING_LOT",
  trade_date: "2025-03-31",
  quantity: "3.0000",
  price: "3333.333333333333333333333333",
  amount: "10000.00",
  fees: "0.00",
});
assert.deepEqual(
  changedEventFields(cas, { ...cas, price: "3333.33333333333333333333333300" }),
  {}
);
assert.equal(
  eventEditHint(cas, { ...cas, price: "3333.33333333333333333333333300" }),
  null
);
assert.equal(
  eventEditSavedMessage(cas, { ...cas, price: "3333.33333333333333333333333300" }, 3, "Fund"),
  "No changes"
);
// A different long price is still sent and the hint shows the API's bound error.
assert.equal(
  eventEditHint(cas, { ...cas, price: "3333.333333333333333333333334" }),
  "The price can have at most 8 decimal places."
);

// A worked-out value with more than 15 digits before the decimal point shows the API's error.
const bigBuy = eventFormValues({
  event_type: "BUY",
  trade_date: "2025-01-10",
  quantity: "100000000000000",
  price: "1",
  amount: "100000000000000",
  fees: "0",
});
assert.equal(
  eventEditHint(bigBuy, { ...bigBuy, price: "100000000000000" }),
  "The amount can have at most 15 digits before the decimal point."
);
const bigPrice = eventFormValues({
  event_type: "BUY",
  trade_date: "2025-01-10",
  quantity: "0.00000001",
  price: "1000000",
  amount: "0.01",
  fees: "0",
});
assert.equal(
  eventEditHint(bigPrice, { ...bigPrice, amount: "100000000000000" }),
  "The price can have at most 15 digits before the decimal point."
);

// When several fields are wrong, the hint reports errors in the API's order: quantity, amount,
// fees, price.
assert.equal(
  eventEditHint(lt, { ...lt, price: "1e5", amount: "1,000" }),
  "Write the amount without commas, e.g. 120000.50."
);
assert.equal(
  eventEditHint(lt, { ...lt, price: "1e5", fees: "1,000" }),
  "Write the fees without commas, e.g. 120000.50."
);
assert.equal(
  eventEditHint(lt, { ...lt, quantity: "1e5", amount: "1,000" }),
  "Write the quantity in plain decimal notation, e.g. 120000.50, not an exponent."
);

// A price-only edit on a priced cash-value event derives amount = quantity x price.
const redemption = eventFormValues({
  event_type: "REDEMPTION",
  trade_date: "2025-01-10",
  quantity: "10",
  price: "100",
  amount: "1000",
  fees: "0",
});
assert.equal(
  eventEditHint(redemption, { ...redemption, price: "120" }),
  "Amount will become ₹1,200.00"
);

// Derived price/amount rounding to zero is refused with the API's message.
// Derived price/amount rounding to zero is refused with the API's message.
const lt85 = eventFormValues({
  event_type: "BUY",
  trade_date: "2017-11-20",
  quantity: "400",
  price: "975.00",
  amount: "390000.00",
  fees: "195.00",
});
assert.equal(
  eventEditHint(lt85, { ...lt85, quantity: "999999999999999" }),
  "The price would round to zero. Increase the amount or decrease the quantity."
);
const tiny = eventFormValues({
  event_type: "BUY",
  trade_date: "2025-01-10",
  quantity: "0.00000001",
  price: "100000000000",
  amount: "1000",
  fees: "0",
});
assert.equal(
  eventEditHint(tiny, { ...tiny, price: "0.00000001" }),
  "The amount would round to zero. Increase the quantity or price."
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
