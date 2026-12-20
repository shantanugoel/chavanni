import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import type { BatchItem, DiffFilter } from "../../lib/inbox";
import { InboxPreviewItem } from "./InboxPreviewItem";
import { UnknownFileGuidance } from "./UnknownFileGuidance";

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
        setAnswers={noop}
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
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    expect(container.textContent).toContain(reason);
  });

  it("explains where removed rows can be brought back when a file is already imported", () => {
    const item = batchItem(reason);
    (item.preview as unknown as { already_imported: boolean }).already_imported = true;
    const { container } = render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("already imported");
    expect(text).toContain("Remove holding");
    expect(text).toContain("every import that holds those rows");
    expect(text).toContain("Import history");
    expect(text).toContain("by hand");
  });
});


describe("UnknownFileGuidance", () => {
  it("shows the file kind, masked columns and what to download instead", () => {
    const { container } = render(
      <UnknownFileGuidance
        info={{
          code: "unknown_file",
          message: "This looks like a Groww export.",
          file_kind: "csv",
          file_kind_label: "CSV file",
          brand: "Groww",
          columns: ["Order Date", "Account ******234F"],
          other_columns: 2,
          supported_formats: [
            { name: "Chavanni CSV", format: "CSV", download: "Download the template" },
          ],
          recommended_downloads: [
            { name: "Chavanni CSV", format: "CSV", download: "Download the template" },
          ],
        }}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("Groww");
    expect(text).toContain("Order Date");
    expect(text).toContain("Account ******234F");
    expect(text).toContain("and 2 others");
    expect(text).toContain("Chavanni CSV");
    expect(text).toContain("Download the template");
  });
});

describe("InboxPreviewItem column mapping refusal", () => {
  it("shows the matching button on a status refusal so the named step is offered", () => {
    const item: BatchItem = {
      ...batchItem("status"),
      preview: null,
      error: "Zerodha tradebook line 2: the status 'Partly filled' is not known.",
      mappingOffer: {
        code: "column_mapping_suggested",
        message: "Zerodha tradebook line 2: the status 'Partly filled' is not known.",
        can_match_columns: true,
      },
    };
    render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
        previewWithMapping={vi.fn(async () => ({}) as never)}
      />
    );
    expect(screen.getByText(/Partly filled/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Match the columns yourself" })).toBeTruthy();
  });
});
