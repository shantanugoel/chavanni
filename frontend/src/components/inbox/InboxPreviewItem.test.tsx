import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import type { BatchItem, DiffFilter } from "../../lib/inbox";
import { InboxPreviewItem } from "./InboxPreviewItem";

type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];

function batchItem(reason: string): BatchItem {
  const preview = {
    new_count: 0,
    duplicate_count: 0,
    conflict_count: 1,
    settles_count: 0,
    question_count: 0,
    diff_events: [
      {
        row_index: 0,
        status: "conflict",
        reason,
        account_key: "acc",
        account_label: "Zerodha · ZRD-01",
        instrument_key: "INE040A01034",
        instrument_name: "HDFC Bank Ltd",
        isin: "INE040A01034",
        event_type: "BUY",
        trade_date: "2026" + "-04-10",
        quantity: "10",
        price: "1750.00",
        amount: "17500.00",
        fees: "18.00",
        settled_quantity: "0.0000",
      },
    ],
    depository_groups: [],
    settled_depository: [],
    warnings: [],
  } as unknown as ImportPreviewResponse;
  return {
    id: "file-1",
    file: new File(["a"], "tradebook.csv", { type: "text/csv" }),
    preview,
    error: null,
    conflictResolutions: {},
    depositoryAnswers: {},
    commitResult: null,
    commitError: null,
  };
}

const noop = () => {};
const setDiffFilter: React.Dispatch<React.SetStateAction<Record<string, DiffFilter>>> = () => {};

describe("InboxPreviewItem privacy", () => {
  const reason =
    "Existing row has amount ₹1000.00 (₹0.01 per unit); compare with ₹39.78.";

  it("masks every amount in a conflict reason when privacy mode is on", () => {
    const { container } = render(
      <InboxPreviewItem
        item={batchItem(reason)}
        privacy
        setBatchItems={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("₹••••");
    expect(text).not.toMatch(/₹\s*[\d,]/);
    expect(text).not.toContain("1000.00");
    expect(text).not.toContain("0.01");
    expect(text).not.toContain("39.78");
  });

  it("shows the full conflict reason when privacy mode is off", () => {
    const { container } = render(
      <InboxPreviewItem
        item={batchItem(reason)}
        privacy={false}
        setBatchItems={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    expect(container.textContent).toContain(reason);
  });
});
