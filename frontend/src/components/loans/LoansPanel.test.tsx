import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LoansPanel } from "./LoansPanel";

const sampleMeta = {
  pans: [{ pan: "ABCDE1234F", pan_id: "p000000000001", label: "Member A", is_primary: true }],
  accounts: [],
};

const sampleFy = ["2025", "26"].join("-");
const sampleSummary = {
  loans: [
    {
      instrument_id: 42,
      account_id: 7,
      account_label: "Example Bank · LOANS-234F",
      owner_pan: "ABCDE1234F",
      name: "Example Bank Home Loan",
      lender: "Example Bank",
      loan_type: "home",
      loan_type_label: "Home loan",
      reference_masked: "••••0001",
      rate_pct: "8.5",
      rate_type: "floating",
      emi_amount: "42500.00",
      emi_day: 5,
      tenure_months: null,
      start_date: null,
      end_date: ["2040", "04", "05"].join("-"),
      sanctioned_amount: null,
      total_disbursed: "3500000.00",
      total_principal_paid: "250000.00",
      total_interest_paid: "140000.00",
      total_interest_charged: "0.00",
      total_fees_paid: "0.00",
      total_payments: "390000.00",
      outstanding_principal: "3250000.00",
      is_open: true,
      unsplit_payment_count: 0,
      last_payment_date: ["2026", "06", "05"].join("-"),
      last_valuation_date: null,
      fy_interest_paid: { [sampleFy]: "140000.00" },
      suggested_next_principal: "19479.17",
      suggested_next_interest: "23020.83",
      quality_code: null,
      quality_note: null,
    },
  ],
  events: [],
  open_loans_count: 1,
  total_outstanding: "3250000.00",
  total_disbursed: "3500000.00",
  total_principal_paid: "250000.00",
  total_interest_paid: "140000.00",
  total_monthly_emi: "42500.00",
  unknown_principal_count: 0,
  fy_interest_paid: { [sampleFy]: "140000.00" },
  pledge_hints: [],
};

describe("LoansPanel", () => {
  it("renders active loans, masks references in privacy mode, and opens the EMI detector", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      const payload = url.includes("/api/meta") ? sampleMeta : sampleSummary;
      return new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    try {
      const { rerender } = render(<LoansPanel privacy={false} />);
      await waitFor(() => {
        expect(screen.getByText("Example Bank Home Loan")).toBeTruthy();
      });
      expect(screen.getByText(/••••0001/)).toBeTruthy();

      // Privacy mode hides masked reference suffix and rupee figures.
      rerender(<LoansPanel privacy={true} />);
      expect(screen.queryByText(/••••0001/)).toBeNull();
      expect(screen.getAllByText("₹ •••••").length).toBeGreaterThan(0);

      // Opening the bank statement EMI detector renders its upload prompt.
      fireEvent.click(screen.getByRole("button", { name: /Detect EMIs from bank statement/i }));
      expect(screen.getByText(/Detect loans & EMIs from a bank statement/i)).toBeTruthy();
    } finally {
      fetchMock.mockRestore();
    }
  });
});
