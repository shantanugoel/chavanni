import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../api/schema";
import { TaxPage } from "./TaxPage";

type GainsResponse = components["schemas"]["GainsResponse"];

const FY = [2024, 25].join("-");
const exact = { state: "exact", label: "Exact", reasons: [] };

function gainsWithExemptionOrder(shown: boolean): GainsResponse {
  return {
    fy: FY,
    pan: "ABCDE1234F",
    rows: [],
    incomplete_rows: [],
    excluded_sales_count: 0,
    totals_complete: true,
    guessed_class_count: 0,
    speculative_rows: [],
    speculative_rows_count: 0,
    speculative_gain: "0.00",
    rows_filter: "all",
    stcg_111a_gain: "0.00",
    stcg_slab_gain: "0.00",
    ltcg_112a_gain: "300000.00",
    ltcg_112_gain: "0.00",
    exempt_gain: "0.00",
    ltcg_112a_exemption_limit: "125000.00",
    ltcg_112a_exemption_used: "125000.00",
    ltcg_112a_taxable: "175000.00",
    ltcg_112a_headroom: "0.00",
    estimated_stcg_111a_tax: "0.00",
    estimated_ltcg_112a_tax: "21250.00",
    estimated_ltcg_112_tax: "0.00",
    estimate_leaves_out: [],
    loss_set_off_rule_status: "not_verified",
    loss_set_off_rule_ref: "docs/tax-rules.md#loss-set-off",
    loss_set_off_note: "Not verified: loss order.",
    exemption_order_rule_ids: shown ? ["ltcg_112a_exemption_order_fy2024_25"] : [],
    exemption_order_rules: [],
    exemption_order_rule_evidence: shown ? "unverified" : null,
    exemption_order_note: shown
      ? "Not verified: the law does not say whether the exemption is set against the 10% or 12.5% gains first."
      : null,
    gains_quality: exact,
    tax_quality: exact,
    unknown_figures: [],
    section_totals: [],
    rules_disclaimer: "Estimate, not tax advice.",
  } as unknown as GainsResponse;
}

function renderPage(
  shown: boolean,
  pack?: { complete: boolean; count: number },
  changed: Partial<GainsResponse> = {},
  privacy = false,
  onSaveResidency = vi.fn().mockResolvedValue(undefined)
) {
  const gains = { ...gainsWithExemptionOrder(shown), ...changed };
  if (pack) {
    gains.tax_pack_complete = pack.complete;
    gains.tax_pack_missing_count = pack.count;
  }
  return render(
    <TaxPage
      pans={[
        { pan_id: "p1", pan: "ABCDE1234F", label: "Asha Example", is_primary: true },
      ]}
      selectedPan="p1"
      onSelectPan={vi.fn()}
      availableFys={[FY]}
      selectedFy={FY}
      onSelectFy={vi.fn()}
      gains={gains}
      harvest={null}
      income={null}
      taxLabels={null}
      privacy={privacy}
      themeKey="light"
      onEditEvent={vi.fn().mockResolvedValue(undefined)}
      onOpenTaxClass={vi.fn()}
      onSaveResidency={onSaveResidency}
      onPricesSaved={vi.fn().mockResolvedValue(undefined)}
    />
  );
}

describe("TaxPage split-year exemption-order note", () => {
  it("shows the Not verified label beside both the exemption and estimated tax when it applies", () => {
    renderPage(true);
    const exemption = screen.getByTestId("exemption-order-exemption");
    expect(exemption.textContent).toContain("Exemption set against 10% gains first");
    expect(exemption.textContent).toContain("Not verified");

    const estimated = screen.getByTestId("exemption-order-estimated-tax");
    expect(estimated.textContent).toContain(
      "Estimated tax uses the exemption on 10% gains first"
    );
    expect(estimated.textContent).toContain("Not verified");
  });

  it("shows neither note when the exemption order does not change the tax", () => {
    renderPage(false);
    expect(screen.queryByTestId("exemption-order-exemption")).toBeNull();
    expect(screen.queryByTestId("exemption-order-estimated-tax")).toBeNull();
  });

  it("renders the rules disclaimer from the API response", () => {
    renderPage(false, undefined, {
      rules_disclaimer: "Estimate, not tax advice. Checked on 2099-01-01.",
    });
    expect(screen.getByText("Estimate, not tax advice. Checked on 2099-01-01.")).toBeTruthy();
  });
});

describe("TaxPage exemption left", () => {
  it("stays a figure when only the tax-free room is unknown", () => {
    renderPage(false, undefined, {
      ltcg_112a_exemption_left: "31700.00",
      ltcg_112a_headroom: "31700.00",
      totals_complete: false,
      unknown_figures: ["ltcg_112a_headroom"],
    });
    expect(screen.getByText(/Exemption left:/).textContent).toContain("31,700");
    expect(screen.getByText(/Tax-free room left:/).textContent).toContain("—");
  });
});

describe("TaxPage banner", () => {
  it("tells sales that are left out from sales that are counted unverified", () => {
    const doubtful: Partial<GainsResponse> = {
      tax_quality: {
        state: "incomplete",
        label: "Incomplete",
        note: null,
        link_path: null,
        reasons: [],
        groups: [
          { left_out: true, count: 1, value: "107200.00", labels: ["Cost unknown", "Purchase date unknown"] },
          { left_out: false, count: 4, value: "654285.00", labels: ["Tax reading not verified"] },
        ],
      },
    };
    const { unmount } = renderPage(false, undefined, doubtful);
    expect(screen.getByText(/left out/).textContent).toMatch(/^1 sale · ₹1.07 L .*cost.*date/);
    expect(screen.getByText(/counted/).textContent).toMatch(/^4 sales · ₹6.54 L .*tax reading/);
    unmount();
    renderPage(false, undefined, doubtful, true);
    expect(screen.getByText(/counted/).textContent).toMatch(/^4 sales · ₹•••• /);
  });
});

describe("TaxPage foreign shares and dividends", () => {
  const foreign_tax = { residency: "unknown", disclaimer: "Best effort, not verified." };

  it("asks nothing when the year has no foreign shares or dividends", () => {
    renderPage(false);
    expect(screen.queryByRole("region", { name: "Foreign shares and dividends" })).toBeNull();
  });

  it("names foreign shares on the slab tile only when its figure counts them", () => {
    const tile = "Debt / specified funds (Slab)";
    const { unmount } = renderPage(false);
    expect(screen.getByText(tile)).toBeTruthy();
    unmount();
    renderPage(false, undefined, { slab_includes_foreign: true });
    expect(screen.getByText(`${tile} and short-term foreign shares`)).toBeTruthy();
  });

  it("saves the residency answer and keeps a refused answer's reason on screen", async () => {
    const save = vi.fn().mockRejectedValueOnce(new Error("Could not reach Chavanni."));
    save.mockResolvedValue(undefined);
    renderPage(false, undefined, { foreign_tax }, false, save);
    expect(screen.getByText("Best effort, not verified.")).toBeTruthy();
    const yes = screen.getByRole("button", { name: "Yes" });
    expect(yes.getAttribute("aria-pressed")).toBe("false");
    await userEvent.click(yes);
    expect(await screen.findByText("Could not reach Chavanni.")).toBeTruthy();
    await userEvent.click(yes);
    expect(save).toHaveBeenLastCalledWith("p1", FY, true);
    await waitFor(() => expect(screen.queryByText("Could not reach Chavanni.")).toBeNull());
  });

  it("shows an unknown other-method total as unknown, with how many sales are missing", () => {
    renderPage(false, undefined, {
      foreign_tax: { ...foreign_tax, residency: "yes" },
      other_method: { short_gain: "0.00", long_gain: null, employee_sales: 0, missing_sales: 1, note: "Not known: 1 sale has no figure by this method." },
    });
    const totals = screen.getByTestId("other-method-totals");
    expect(totals.textContent).toMatch(/Long term: —/);
    expect(totals.textContent).toContain("Not known: 1 sale has no figure by this method.");
  });
});

describe("TaxPage foreign assets tab", () => {
  it("is there only for a person and year with something foreign", () => {
    const { unmount } = renderPage(false);
    expect(screen.queryByRole("tab", { name: "Foreign assets" })).toBeNull();
    unmount();
    renderPage(false, undefined, { foreign_worksheets: true });
    expect(screen.getByRole("tab", { name: "Foreign assets" })).toBeTruthy();
  });
});

describe("TaxPage sales needing details", () => {
  const quality = { state: "incomplete", label: "Incomplete", reasons: [], groups: [] };
  const left_out = {
    sell_event_id: 1,
    lot_id: 2,
    instrument_id: 3,
    instrument_name: "Example Inc",
    account_label: "Broker",
    kind: "equity",
    units: "10.0000",
    sell_date: "2025-03-03",
    actual_cost: "123645.00",
    sale_consideration: "198440.00",
    gain: "74795.00",
    status: "work_this_out_by_hand",
    rules: [],
    assumptions: [],
    quality,
  };
  const withRow = (extra: object) =>
    renderPage(false, undefined, {
      incomplete_rows: [{ ...left_out, ...extra }],
    } as unknown as Partial<GainsResponse>);

  it("shows the API's note on rupee figures that aren't tax figures", () => {
    withRow({ figures_note: "They aren't tax figures." });
    expect(screen.getByText("They aren't tax figures.")).toBeTruthy();
  });

  it("adds no note when the API sends none", () => {
    withRow({});
    expect(screen.getByText("Example Inc")).toBeTruthy();
    expect(screen.queryByText(/tax figures/)).toBeNull();
  });
});

describe("TaxPage tax pack download", () => {
  it("shows Download tax pack with a Complete line and a safe PAN-id link", () => {
    renderPage(false, { complete: true, count: 0 });
    const link = screen.getByRole("link", { name: /Download tax pack/ });
    expect(link.getAttribute("href")).toBe("/api/tax-pack.zip?fy=2024-25&pan_id=p1");
    expect(screen.getByTestId("tax-pack-status").textContent).toBe("Complete");
    expect(link.getAttribute("href")).not.toContain("ABCDE1234F");
  });

  it("still allows download and shows Incomplete with the count", () => {
    renderPage(false, { complete: false, count: 2 });
    const link = screen.getByRole("link", { name: /Download tax pack/ });
    expect(link.getAttribute("href")).toBe("/api/tax-pack.zip?fy=2024-25&pan_id=p1");
    expect(screen.getByTestId("tax-pack-status").textContent).toBe(
      "Incomplete: 2 things missing"
    );
  });
});

describe("TaxPage tax pack error and accessibility", () => {
  it("ties the status line to the download link with aria-describedby", () => {
    renderPage(false, { complete: true, count: 0 });
    const link = screen.getByRole("link", { name: /Download tax pack/ });
    expect(link.getAttribute("aria-describedby")).toBe("tax-pack-status");
    expect(screen.getByTestId("tax-pack-status").id).toBe("tax-pack-status");
  });

  it("stays on the page and shows the app's normal error message when the download fails", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Could not build the tax pack." }), {
        status: 500,
        headers: { "Content-Type": "application/json" },
      })
    );
    try {
      const user = userEvent.setup();
      renderPage(false, { complete: true, count: 0 });
      const link = screen.getByRole("link", { name: /Download tax pack/ });
      await user.click(link);
      await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Could not build the tax pack."));
      expect(screen.getByRole("link", { name: /Download tax pack/ })).toBeTruthy();
      expect(window.location.pathname).not.toContain("tax-pack");
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
