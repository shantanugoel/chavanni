import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ColumnMappingPlan } from "../../lib/inbox";
import { ColumnMappingPanel } from "./ColumnMappingPanel";

const apiJson = vi.fn();

vi.mock("../../lib/api", () => ({
  apiJson: (...args: unknown[]) => apiJson(...args),
}));

function plan(overrides: Partial<ColumnMappingPlan> = {}): ColumnMappingPlan {
  return {
    file_kind: "csv",
    file_kind_label: "CSV file",
    columns: [
      { index: 0, name: "Trade Date", field: "date", suggested_field: "date" },
      { index: 1, name: "Type", field: "type", suggested_field: "type" },
      { index: 2, name: "Stock Name", field: "name", suggested_field: "name" },
      { index: 3, name: "Qty", field: "quantity", suggested_field: "quantity" },
      { index: 4, name: "Rate", field: "price", suggested_field: "price" },
    ],
    sheets: [],
    selected_sheet: null,
    sheet_question: false,
    hidden_sheet_notice: null,
    formula_notice: null,
    nps_notice: null,
    mapping: {
      file_kind: "csv",
      columns: ["Trade Date", "Type", "Stock Name", "Qty", "Rate"],
      fields: ["date", "type", "name", "quantity", "price"],
      kind: "shares_etf",
      account_name: "Made Up Broker",
      date_order: null,
      type_source: "column",
      words: { Buy: "buy" },
      instruments: {},
      amount_includes_fees: false,
    },
    questions: {
      kind: { needed: false, value: "shares_etf" },
      date_order: { needed: true, value: null, reason: null },
      type_source: { needed: false, value: "column", options: [] },
      words: [
        {
          word: "Buy",
          count: 2,
          value: "buy",
          suggested: "buy",
          restricted: false,
          allowed: ["buy", "sell", "leave_out"],
          note: null,
        },
      ],
      instruments: [],
    },
    sample_rows: [
      {
        date: "10 Apr 2026",
        event_type: "Buy",
        name: "Made Up Ltd",
        quantity: "10",
        price: "100",
        amount: "1000.00",
        fees: "0.00",
        stt: null,
      },
    ],
    left_out: [{ reason: "Total row", count: 1 }],
    errors: [],
    error_count: 0,
    missing: ["Choose the date order for the Trade Date column: day/month/year or month/day/year."],
    can_preview: false,
    warnings: [],
    saved_mapping: null,
    ...overrides,
  } as ColumnMappingPlan;
}

describe("ColumnMappingPanel", () => {
  beforeEach(() => {
    apiJson.mockReset();
  });

  it("shows labelled column selects, questions and sample rows", async () => {
    apiJson.mockResolvedValue(plan());
    render(
      <ColumnMappingPanel
        file={new File(["a,b\n1,2\n"], "unknown.csv", { type: "text/csv" })}
        fileName="unknown.csv"
        onContinue={vi.fn()}
        onClose={vi.fn()}
      />
    );
    await waitFor(() => expect(screen.getByLabelText("Meaning for Trade Date")).toBeTruthy());
    expect((screen.getByLabelText("Meaning for Trade Date") as HTMLSelectElement).value).toBe(
      "date"
    );
    expect((screen.getByLabelText("Meaning for Stock Name") as HTMLSelectElement).value).toBe(
      "name"
    );
    expect(screen.getByLabelText("Account name")).toBeTruthy();
    expect(screen.getByLabelText("Date order")).toBeTruthy();
    expect(screen.getByLabelText("Meaning of Buy")).toBeTruthy();
    expect(screen.getByText("First rows as Chavanni reads them")).toBeTruthy();
    expect(screen.getByText("10 Apr 2026")).toBeTruthy();
    expect(screen.getByText(/Total row \(1 row\)/)).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Continue to preview" }) as HTMLButtonElement).disabled
    ).toBe(true);
  });

  it("sends a changed column meaning back to the plan and enables Continue when ready", async () => {
    apiJson.mockResolvedValueOnce(plan());
    const ready = plan({
      questions: {
        ...plan().questions,
        date_order: { needed: false, value: "dmy", reason: null },
      },
      missing: [],
      can_preview: true,
      mapping: { ...plan().mapping, date_order: "dmy" },
    });
    apiJson.mockResolvedValueOnce(ready);
    const onContinue = vi.fn().mockResolvedValue(undefined);
    render(
      <ColumnMappingPanel
        file={new File(["a,b\n1,2\n"], "unknown.csv", { type: "text/csv" })}
        fileName="unknown.csv"
        onContinue={onContinue}
        onClose={vi.fn()}
      />
    );
    await waitFor(() => expect(screen.getByLabelText("Meaning for Qty")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Meaning for Stock Name"), {
      target: { value: "ticker" },
    });
    await waitFor(() => expect(apiJson).toHaveBeenCalledTimes(2));
    const sent = JSON.parse(
      (apiJson.mock.calls[1][1] as RequestInit).body instanceof FormData
        ? String(((apiJson.mock.calls[1][1] as RequestInit).body as FormData).get("mapping"))
        : "{}"
    );
    expect(sent.fields[2]).toBe("ticker");
    await waitFor(() =>
      expect(
        (screen.getByRole("button", { name: "Continue to preview" }) as HTMLButtonElement).disabled
      ).toBe(false)
    );
    fireEvent.click(screen.getByRole("button", { name: "Continue to preview" }));
    await waitFor(() => expect(onContinue).toHaveBeenCalled());
  });
});
