import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../api/schema";
import { DataHealthPage } from "./DataHealthPage";

type DataHealthResponse = components["schemas"]["DataHealthResponse"];
type DataHealthItemDto = components["schemas"]["DataHealthItemDto"];

/** `count` items that share one reason, as Quality groups them. */
function dataWith(code: string, label: string, count: number): DataHealthResponse {
  const items: DataHealthItemDto[] = Array.from({ length: count }, (_, i) => ({
    key: `${code}:${i + 1}`,
    category: "tax",
    code,
    label,
    state: "unknown",
    subject: `Share ${i + 1}`,
    subject_kind: "instrument",
    instrument_id: i + 1,
    count: 1,
    value: null,
    value_unknown: true,
    explanation: `${label}.`,
    detail: null,
    link_path: null,
    link_label: null,
  }));
  return {
    as_of: "2026-12-27",
    scope: "Family",
    pan_id: null,
    bucket: "all",
    empty: false,
    summary: {
      holdings_count: count,
      priced_holdings_count: 0,
      complete_holdings_count: 0,
      unpriced_count: count,
      rate_missing_count: 0,
      priced_value: null,
      complete_value: null,
      complete_pct: null,
      attention_count: count,
      all_clear: false,
      checked: { holdings: count, reconcile_rows: 0, sources: 0, feeds: 0, backup: false },
    },
    items,
    sources: [],
    feeds: [],
    backup: {
      last_good_date: null,
      file: null,
      kind: null,
      size_bytes: null,
      modified_at: null,
      limit_days: 7,
      age_days: null,
      stale: false,
      status: "missing",
      last_run_status: null,
      last_run_at: null,
      last_error: null,
    },
  };
}

describe("DataHealthPage", () => {
  it("renders token_expiring_soon warnings even when the ledger is empty", () => {
    const emptyWithTokenWarning: DataHealthResponse = {
      as_of: ["2026", "12", "23"].join("-"),
      scope: "Family",
      pan_id: null,
      bucket: "all",
      empty: true,
      summary: {
        holdings_count: 0,
        priced_holdings_count: 0,
        complete_holdings_count: 0,
        unpriced_count: 0,
        rate_missing_count: 0,
        priced_value: null,
        complete_value: null,
        complete_pct: null,
        attention_count: 1,
        all_clear: false,
        checked: {
          holdings: 0,
          reconcile_rows: 0,
          sources: 0,
          feeds: 0,
          backup: false,
        },
      },
      items: [
        {
          key: "token_expiring_soon:1",
          category: "token",
          code: "token_expiring_soon",
          label: "Connected app token expiring soon",
          state: "incomplete",
          subject: "Email CAS",
          subject_kind: "token",
          count: 1,
          value: null,
          value_unknown: true,
          explanation: "Token 'Email CAS' is in use and expires in 10 days.",
          detail: "Expires 2027-01-02 IST (10d left)",
          link_path: "/settings?tab=mcp",
          link_label: "Open Connected apps & AI",
        },
      ],
      sources: [],
      feeds: [],
      backup: {
        last_good_date: null,
        file: null,
        kind: null,
        size_bytes: null,
        modified_at: null,
        limit_days: 7,
        age_days: null,
        stale: false,
        status: "missing",
        last_run_status: null,
        last_run_at: null,
        last_error: null,
      },
    };

    render(
      <DataHealthPage
        data={emptyWithTokenWarning}
        privacy={false}
        accounts={[]}
        onNavigate={vi.fn()}
      />
    );

    expect(screen.getByText("Nothing to check yet")).toBeTruthy();
    expect(screen.getByText("Connected app token expiring soon")).toBeTruthy();
    expect(screen.getByText("Email CAS")).toBeTruthy();
  });

  it("lists every instrument question with no toggle, and a bulk answer covers the last one", () => {
    render(
      <DataHealthPage
        data={dataWith("listing_not_known", "Listing not known", 7)}
        privacy={false}
        onNavigate={vi.fn()}
      />
    );

    for (let i = 1; i <= 7; i++) {
      expect(screen.getByRole("group", { name: `Is Share ${i} listed in India?` })).toBeTruthy();
    }
    expect(screen.queryByRole("button", { name: /show \d+ more/i })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "All listed in India" }));
    const last = screen.getByRole("group", { name: "Is Share 7 listed in India?" });
    expect(
      within(last).getByRole("button", { name: "Listed in India" }).getAttribute("aria-pressed")
    ).toBe("true");
    expect(screen.getByRole("button", { name: "Save 7 answers" })).toBeTruthy();
  });

  it("expands and collapses a long group that isn't a question", () => {
    render(
      <DataHealthPage
        data={dataWith("price_missing", "Price missing", 7)}
        privacy={false}
        onNavigate={vi.fn()}
      />
    );

    expect(screen.queryByText("Share 7")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /show 4 more/i }));
    expect(screen.getByText("Share 7")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.queryByText("Share 7")).toBeNull();
  });
});
