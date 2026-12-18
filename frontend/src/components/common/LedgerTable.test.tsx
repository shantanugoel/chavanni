import type { ColumnDef } from "@tanstack/react-table";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { LedgerTable } from "./LedgerTable";

interface Row {
  name: string;
  amount: number;
}

const rows: Row[] = [
  { name: "Alpha Fund", amount: 100 },
  { name: "Beta Stock", amount: 200 },
  { name: "Gamma ETF", amount: 300 },
];

const columns: ColumnDef<Row, unknown>[] = [
  { accessorKey: "name", header: "Instrument" },
  { accessorKey: "amount", header: "Amount" },
];

describe("LedgerTable filtering and totals", () => {
  it("filters rows, updates the count and gives the filtered rows to the toolbar", async () => {
    const user = userEvent.setup();
    render(
      <LedgerTable
        data={rows}
        columns={columns}
        emptyMessage="No matching records."
        renderToolbar={(filtered) => (
          <span data-testid="toolbar-total">
            Toolbar total {filtered.reduce((sum, row) => sum + row.amount, 0)}
          </span>
        )}
        footerRow={
          <tr>
            <td>All rows total</td>
            <td>{rows.reduce((sum, row) => sum + row.amount, 0)}</td>
          </tr>
        }
      />
    );

    expect(screen.getByText("3 rows")).toBeTruthy();
    expect(screen.getByText("Toolbar total 600")).toBeTruthy();
    expect(screen.getByText("All rows total")).toBeTruthy();
    expect(screen.getByText("Alpha Fund")).toBeTruthy();
    expect(screen.getByText("Beta Stock")).toBeTruthy();
    expect(screen.getByText("Gamma ETF")).toBeTruthy();

    const filter = screen.getByPlaceholderText("Filter rows…");
    await user.type(filter, "beta");
    expect(screen.getByText("Showing 1 of 3")).toBeTruthy();
    expect(screen.getByText("Toolbar total 200")).toBeTruthy();
    expect(screen.getByText("Beta Stock")).toBeTruthy();
    expect(screen.queryByText("Alpha Fund")).toBeNull();
    expect(screen.queryByText("Gamma ETF")).toBeNull();
    expect(screen.getByText("All rows total")).toBeTruthy();

    await user.type(filter, " not there");
    expect(screen.getByText("Showing 0 of 3")).toBeTruthy();
    expect(screen.getByText("No matching records.")).toBeTruthy();
    expect(screen.getByText("Toolbar total 0")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Clear filter" }));
    expect(screen.getByText("3 rows")).toBeTruthy();
    expect(screen.getByText("Toolbar total 600")).toBeTruthy();
  });

  it("focuses the filter with the / shortcut and sorts when a header is clicked", async () => {
    const user = userEvent.setup();
    render(<LedgerTable data={rows} columns={columns} numericColumnIds={["amount"]} />);

    await user.keyboard("/");
    const filter = screen.getByPlaceholderText("Filter rows…");
    expect(document.activeElement).toBe(filter);

    await user.click(screen.getByRole("columnheader", { name: "Amount" }));
    expect(screen.getAllByRole("row").slice(1)[0].textContent).toContain("Gamma ETF");
    await user.click(screen.getByRole("columnheader", { name: "Amount" }));
    expect(screen.getAllByRole("row").slice(1)[0].textContent).toContain("Alpha Fund");
  });
});
