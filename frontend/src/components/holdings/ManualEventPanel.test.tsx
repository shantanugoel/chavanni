import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ApiError } from "../../lib/api";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { ManualEventPanel, type ManualPayload } from "./ManualEventPanel";

type PanDto = components["schemas"]["PanDto"];

const pans = [
  { pan: "ABCDE1234F", pan_id: "p1", label: "Primary", is_primary: true },
  { pan: "QQQQQ1111Q", pan_id: "p2", label: "Member", is_primary: false },
] as unknown as PanDto[];

describe("ManualEventPanel", () => {
  it("says which account the entry was saved in using the API answer", async () => {
    const onAddManualEvent = vi.fn(
      async (_payload: ManualPayload) => ({
        account_label: "Zerodha · HOME-1-111Q",
        account_external_id: "HOME-1-111Q",
      })
    );
    const onSaved = vi.fn();
    const onClose = vi.fn();
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={onClose}
        onSaved={onSaved}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Share Ltd" },
    });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.change(screen.getByLabelText("Account name (optional)"), {
      target: { value: "HOME-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() =>
      expect(onSaved).toHaveBeenCalledWith("Saved in Zerodha · HOME-1-111Q")
    );
    expect(onAddManualEvent).toHaveBeenCalledTimes(1);
    expect(onAddManualEvent.mock.calls[0][0]).toMatchObject({
      pan: "ABCDE1234F",
      account_external_id: "HOME-1",
      event_type: "BUY",
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("does not show a computed total for a custom asset", () => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={vi.fn()}
      />
    );
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "custom" } });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "1000" } });
    expect(screen.queryByText(/Computed total/)).toBeNull();
    expect(screen.getByPlaceholderText("Enter amount")).toBeTruthy();
  });

  it("resets the event type to one that fits when the asset kind goes EPF and back to stock", () => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={vi.fn()}
      />
    );
    const kind = screen.getByLabelText("Asset kind") as HTMLSelectElement;
    const eventType = screen.getByLabelText("Event type") as HTMLSelectElement;
    expect(eventType.value).toBe("BUY");
    fireEvent.change(kind, { target: { value: "epf" } });
    expect(eventType.value).toBe("CONTRIBUTION");
    fireEvent.change(kind, { target: { value: "equity" } });
    expect(eventType.value).toBe("BUY");
    // A choice that still fits is kept.
    fireEvent.change(eventType, { target: { value: "SELL" } });
    fireEvent.change(kind, { target: { value: "etf" } });
    expect(eventType.value).toBe("SELL");
    // Going to SGB always selects its issue event, never a stock BUY.
    fireEvent.change(eventType, { target: { value: "BUY" } });
    fireEvent.change(kind, { target: { value: "sgb" } });
    expect(eventType.value).toBe("SGB_ISSUE");
  });

  it("shows the event types that fit the chosen asset kind", () => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={vi.fn()}
      />
    );
    const kind = screen.getByLabelText("Asset kind") as HTMLSelectElement;
    const eventType = screen.getByLabelText("Event type") as HTMLSelectElement;
    const options = () => Array.from(eventType.options).map((o) => o.value);
    fireEvent.change(kind, { target: { value: "epf" } });
    expect(options()).toEqual([
      "CONTRIBUTION",
      "INTEREST",
      "VALUATION",
      "OPENING_LOT",
      "WITHDRAWAL",
    ]);
    fireEvent.change(kind, { target: { value: "custom" } });
    expect(options()).toEqual(["BUY", "SELL", "OPENING_LOT", "DIVIDEND", "VALUATION"]);
    expect(eventType.value).toBe("BUY");
  });

  it("sends the same save key on a retry and a new key after a successful save", async () => {
    let fail = true;
    const onAddManualEvent = vi.fn(async () => {
      if (fail) {
        fail = false;
        throw new Error("Chavanni can't be reached. The entry may already be saved; pressing Save again is safe.");
      }
      return { account_label: "Manual · HOME-1" };
    });
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Share Ltd" },
    });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    const firstKey = (onAddManualEvent.mock.calls[0] as unknown as [Record<string, unknown>])[0].save_key;
    expect(typeof firstKey).toBe("string");
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(2));
    const secondKey = (onAddManualEvent.mock.calls[1] as unknown as [Record<string, unknown>])[0].save_key;
    expect(secondKey).toBe(firstKey);
    // The next form attempt gets a new key.
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Second Share Ltd" },
    });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "200" } });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(3));
    const thirdKey = (onAddManualEvent.mock.calls[2] as unknown as [Record<string, unknown>])[0].save_key;
    expect(thirdKey).not.toBe(firstKey);
  });
});

describe("ManualEventPanel save key lifecycle", () => {
  it("keeps the key when people/accounts reload and when reopened with fields kept", async () => {
    const onAddManualEvent = vi.fn(async () => {
      throw new Error("Chavanni can't be reached. The entry may already be saved; pressing Save again is safe.");
    });
    const view = render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "New Person Ltd" },
    });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    const firstKey = (onAddManualEvent.mock.calls[0] as unknown as [Record<string, unknown>])[0].save_key;

    // A refresh added the new person and their account; the open form keeps its fields and key.
    view.rerender(
      <ManualEventPanel
        open
        pans={[...pans, { pan: "ZZZZZ9999Z", pan_id: "p3", label: "New Person", is_primary: false } as unknown as PanDto]}
        accounts={[{ id: 99, institution: "Manual", external_id: "REVIEW3", kind: "demat" } as never]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(2));
    const secondKey = (onAddManualEvent.mock.calls[1] as unknown as [Record<string, unknown>])[0].save_key;
    expect(secondKey).toBe(firstKey);

    // Closing and reopening a form whose fields were kept keeps its key too.
    view.rerender(
      <ManualEventPanel
        open={false}
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    view.rerender(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(3));
    const thirdKey = (onAddManualEvent.mock.calls[2] as unknown as [Record<string, unknown>])[0].save_key;
    expect(thirdKey).toBe(firstKey);
  });
});


describe("ManualEventPanel after a lost answer", () => {
  it("keeps the key when a field changes, so the server can refuse a second entry", async () => {
    const onAddManualEvent = vi
      .fn()
      .mockRejectedValueOnce(new Error("Chavanni can't be reached."))
      .mockRejectedValueOnce(new ApiError(400, "This form was already used for a different entry.", "used", {}));
    render(
      <ManualEventPanel open pans={pans} accounts={[]} onClose={vi.fn()} onAddManualEvent={onAddManualEvent} />
    );
    const keyOf = (call: number) => (onAddManualEvent.mock.calls[call][0] as Record<string, unknown>).save_key;
    fireEvent.change(screen.getByLabelText("Instrument name"), { target: { value: "Made Up Share Ltd" } });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "105" } });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toBe(keyOf(0));
    await screen.findByText("This form was already used for a different entry.");
  });
});

describe("ManualEventPanel shared folio confirmation", () => {
  it("asks before saving into a folio another person already holds", async () => {
    const message =
      "Folio Mutual Fund · 12345678 is already there for PAN ••••••234F. A joint folio is entered once: save this entry under that folio only after you confirm.";
    const onAddManualEvent = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError(409, message, { code: "shared_folio", message }, {})
      )
      .mockResolvedValueOnce({ account_label: "Mutual Fund · 12345678" });
    const onSaved = vi.fn();
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onSaved={onSaved}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "mutual_fund" } });
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Fund" },
    });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.change(screen.getByLabelText("Account name (optional)"), {
      target: { value: "12345678" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    expect(await screen.findByText(message)).toBeTruthy();
    expect(onAddManualEvent).toHaveBeenCalledTimes(1);
    expect(onAddManualEvent.mock.calls[0][0].confirm_shared_folio).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Save in the joint folio" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(onAddManualEvent).toHaveBeenCalledTimes(2);
    expect(onAddManualEvent.mock.calls[1][0]).toMatchObject({ confirm_shared_folio: true });
  });
});

describe("ManualEventPanel form layout and conditional fields", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const renderPanel = (onAddManualEvent = vi.fn()) => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    return onAddManualEvent;
  };

  it("puts asset kind and event type above catalog search", () => {
    renderPanel();
    const kind = screen.getByLabelText("Asset kind");
    const eventType = screen.getByLabelText("Event type");
    const search = screen.getByLabelText(/Search NSE \/ AMFI catalog/);
    expect(kind.compareDocumentPosition(search) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(eventType.compareDocumentPosition(search) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("shows catalog search and identifiers only where they apply", () => {
    renderPanel();
    expect(screen.getByLabelText(/Search NSE \/ AMFI catalog/)).toBeTruthy();
    expect(screen.getByLabelText("ISIN (optional)")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "epf" } });
    expect(screen.queryByLabelText(/Search NSE \/ AMFI catalog/)).toBeNull();
    expect(screen.queryByLabelText("ISIN (optional)")).toBeNull();
    expect(screen.queryByLabelText("Ticker (optional)")).toBeNull();

    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "custom" } });
    expect(screen.queryByLabelText(/Search NSE/)).toBeNull();
    expect(screen.getByLabelText("ISIN (optional)")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "equity" } });
    expect(screen.getByLabelText(/Search NSE \/ AMFI catalog/)).toBeTruthy();
  });

  it("requests catalog results for the chosen asset kind", async () => {
    const fetchMock = vi.fn(async (_url: string) => ({
      ok: true,
      json: async () => [],
    }));
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    fireEvent.change(screen.getByLabelText(/Search NSE \/ AMFI catalog/), {
      target: { value: "HDFC" },
    });
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(String(fetchMock.mock.calls[0][0])).toContain("q=HDFC&kind=equity");
  });

  it("keeps a chosen SGB interest event when a catalog result fills the instrument", async () => {
    const item = {
      id: 7,
      kind: "sgb",
      isin: "IN0020200195",
      amfi_code: null,
      ticker: "SGB2032",
      exchange: "NSE",
      name: "Sovereign Gold Bond 2032",
      plan_type: null,
      latest_price: "7250.00",
    };
    const fetchMock = vi.fn(async (_url: string) => ({
      ok: true,
      json: async () => [item],
    }));
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "sgb" } });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "INTEREST" } });
    fireEvent.change(screen.getByLabelText(/Search NSE/), { target: { value: "SGB" } });
    const result = await screen.findByRole("button", { name: /Sovereign Gold Bond 2032/ });
    fireEvent.click(result);
    expect((screen.getByLabelText("Event type") as HTMLSelectElement).value).toBe("INTEREST");
    expect((screen.getByLabelText("Instrument name") as HTMLInputElement).value).toBe(
      "Sovereign Gold Bond 2032"
    );
    expect((screen.getByLabelText("Interest amount (₹)") as HTMLInputElement).required).toBe(true);
  });

  it("hides quantity and price for EPF contributions and sends safe defaults", async () => {
    const onAdd = renderPanel(vi.fn(async () => ({ account_label: "Manual · EPF-1" })));
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "epf" } });
    expect(screen.queryByLabelText("Quantity")).toBeNull();
    expect(screen.queryByLabelText("Price / NAV")).toBeNull();
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "EPF Account" },
    });
    fireEvent.change(screen.getByLabelText("Contribution amount (₹)"), {
      target: { value: "60000" },
    });
    fireEvent.change(screen.getByLabelText("Employee amount (₹)"), {
      target: { value: "30000" },
    });
    fireEvent.change(screen.getByLabelText("Employer amount (₹)"), {
      target: { value: "30000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    const payload = (onAdd.mock.calls[0] as unknown as [Record<string, unknown>])[0];
    expect(payload).toMatchObject({
      kind: "epf",
      event_type: "CONTRIBUTION",
      quantity: "1",
      price: "1",
      amount: "60000",
      employee_amount: "30000",
      employer_amount: "30000",
    });
    expect(payload.isin).toBeUndefined();
    expect(payload.ticker).toBeUndefined();
  });

  it("sends price equal to amount for an EPF opening balance", async () => {
    const onAdd = renderPanel(vi.fn(async () => ({ account_label: "Manual · EPF-1" })));
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "epf" } });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "OPENING_LOT" } });
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "EPF Account" },
    });
    fireEvent.change(screen.getByLabelText("Opening balance (₹)"), {
      target: { value: "300000" },
    });
    fireEvent.change(screen.getByLabelText(/Part of this balance in the taxable account/), {
      target: { value: "50000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    const payload = (onAdd.mock.calls[0] as unknown as [Record<string, unknown>])[0];
    expect(payload).toMatchObject({
      kind: "epf",
      event_type: "OPENING_LOT",
      quantity: "1",
      price: "300000",
      amount: "300000",
      taxable_corpus: "50000",
    });
  });

  it("drops stale amount and hidden identifiers when the event or kind changes", async () => {
    const onAdd = renderPanel(vi.fn(async () => ({ account_label: "Manual · HOME-1" })));
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Share Ltd" },
    });
    fireEvent.change(screen.getByLabelText("ISIN (optional)"), {
      target: { value: "INE040A01034" },
    });
    fireEvent.change(screen.getByLabelText("Ticker (optional)"), {
      target: { value: "HDFCBANK" },
    });
    fireEvent.change(screen.getByLabelText("Quantity"), { target: { value: "5" } });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.change(screen.getByLabelText("Total amount (₹)"), {
      target: { value: "600" },
    });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "DIVIDEND" } });
    expect(screen.queryByLabelText("Quantity")).toBeNull();
    expect(screen.queryByLabelText("Price / NAV")).toBeNull();
    expect((screen.getByLabelText("Dividend amount (₹)") as HTMLInputElement).value).toBe("");
    fireEvent.change(screen.getByLabelText("Dividend amount (₹)"), {
      target: { value: "250" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    expect(onAdd.mock.calls[0][0]).toMatchObject({
      event_type: "DIVIDEND",
      quantity: "1",
      price: "1",
      amount: "250",
    });

    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "epf" } });
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "EPF Account" },
    });
    fireEvent.change(screen.getByLabelText("Contribution amount (₹)"), {
      target: { value: "1000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(2));
    const epfPayload = (onAdd.mock.calls[1] as unknown as [Record<string, unknown>])[0];
    expect(epfPayload).toMatchObject({ kind: "epf", amount: "1000" });
    expect(epfPayload.isin).toBeUndefined();
    expect(epfPayload.ticker).toBeUndefined();
  });

  it("uses units and a stated value for a custom valuation without a price field", async () => {
    const onAdd = renderPanel(vi.fn(async () => ({ account_label: "Manual · HOME-1" })));
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "custom" } });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "VALUATION" } });
    expect(screen.queryByLabelText("Price / NAV")).toBeNull();
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Plot in Pune" },
    });
    fireEvent.change(screen.getByLabelText("Units"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Stated value (₹)"), {
      target: { value: "100000" },
    });
    expect(screen.queryByText(/Computed total/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    expect(onAdd.mock.calls[0][0]).toMatchObject({
      kind: "custom",
      event_type: "VALUATION",
      quantity: "2",
      price: "1",
      amount: "100000",
    });
  });

  it("uses an amount-only field for SGB interest", async () => {
    const onAdd = renderPanel(vi.fn(async () => ({ account_label: "Manual · HOME-1" })));
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "sgb" } });
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "INTEREST" } });
    expect(screen.queryByLabelText("Quantity")).toBeNull();
    expect(screen.queryByLabelText("Price / NAV")).toBeNull();
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Sovereign Gold Bond 2032" },
    });
    fireEvent.change(screen.getByLabelText("Interest amount (₹)"), {
      target: { value: "1800" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    expect(onAdd.mock.calls[0][0]).toMatchObject({
      kind: "sgb",
      event_type: "INTEREST",
      quantity: "1",
      price: "1",
      amount: "1800",
    });
  });
});

describe("ManualEventPanel edge cases", () => {
  const renderPanel = (
    props: Partial<Parameters<typeof ManualEventPanel>[0]> = {}
  ) => {
    const onAddManualEvent = vi.fn(
      async (_payload: ManualPayload) => ({
        account_label: "Manual · HOME-1",
      })
    );
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
        {...props}
      />
    );
    return onAddManualEvent;
  };

  it("clears instrument details whenever the asset kind changes", () => {
    renderPanel();
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Share Ltd" },
    });
    fireEvent.change(screen.getByLabelText("ISIN (optional)"), {
      target: { value: "INE040A01034" },
    });
    fireEvent.change(screen.getByLabelText("Ticker (optional)"), {
      target: { value: "HDFCBANK" },
    });
    fireEvent.change(screen.getByLabelText("Quantity"), { target: { value: "5" } });
    fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "100" } });
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "custom" } });
    expect((screen.getByLabelText("Instrument name") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("ISIN (optional)") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Ticker (optional)") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Quantity") as HTMLInputElement).value).toBe("1");
    expect((screen.getByLabelText("Price / NAV") as HTMLInputElement).value).toBe("");
  });

  it("keeps trusted prefill identifiers for an existing EPF holding", async () => {
    const onAdd = renderPanel({
      prefill: {
        kind: "epf",
        name: "EPF Account",
        isin: "",
        ticker: "EPF1",
        price: "",
      },
    });
    fireEvent.change(screen.getByLabelText("Contribution amount (₹)"), {
      target: { value: "60000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAdd).toHaveBeenCalledTimes(1));
    expect(onAdd.mock.calls[0][0]).toMatchObject({
      kind: "epf",
      name: "EPF Account",
      ticker: "EPF1",
      event_type: "CONTRIBUTION",
    });
  });

  it("clears the price when a selected catalog result has no latest price", async () => {
    const item = {
      id: 8,
      kind: "equity",
      isin: "INE000A01011",
      amfi_code: null,
      ticker: "UNPRICED",
      exchange: "NSE",
      name: "Unpriced Example Ltd",
      plan_type: null,
      latest_price: null,
    };
    const fetchMock = vi.fn(async (_url: string) => ({
      ok: true,
      json: async () => [item],
    }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      renderPanel();
      fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "123" } });
      fireEvent.change(screen.getByLabelText(/Search NSE/), { target: { value: "Unpriced" } });
      const result = await screen.findByRole("button", { name: /Unpriced Example Ltd/ });
      fireEvent.click(result);
      expect((screen.getByLabelText("Price / NAV") as HTMLInputElement).value).toBe("");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

/** An ISO date, written without a literal that looks like a financial year. */
const on = (y: number, m: number, d: number) =>
  [y, String(m).padStart(2, "0"), String(d).padStart(2, "0")].join("-");

describe("duplicating an entry", () => {
  const accounts = [
    { id: 7, kind: "fixed_income", institution: "EPFO", external_id: "EPF-1", owner_pan: "QQQQQ1111Q" },
  ] as unknown as components["schemas"]["AccountDto"][];

  it("adds it every month except where it is already entered or left out", async () => {
    const save = vi.fn(async (_payload: ManualPayload) => undefined);
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={accounts}
        prefill={{
          kind: "epf", name: "My EPF", isin: "", ticker: "", price: "",
          duplicate: {
            pan: "QQQQQ1111Q", account_id: "7", kind: "epf", name: "My EPF",
            event_type: "CONTRIBUTION", trade_date: on(2025, 1, 31), amount: "7200",
          },
          takenDates: [on(2025, 3, 31)],
        }}
        onClose={vi.fn()}
        onAddManualEvent={save}
      />
    );
    fireEvent.change(screen.getByLabelText(/Repeat every month until/), {
      target: { value: on(2025, 5, 31) },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Leave out 30 Apr/ }));
    fireEvent.click(screen.getByRole("button", { name: "Save 3 transactions" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0]).toMatchObject({
      pan: "QQQQQ1111Q", account_id: "7", trade_date: on(2025, 1, 31), amount: "7200",
      more_dates: [on(2025, 2, 28), on(2025, 5, 31)],
    });
  });

  it("refuses a run that is too long instead of cutting it short", () => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        prefill={{
          kind: "ppf", name: "PPF", isin: "", ticker: "", price: "",
          duplicate: { kind: "ppf", name: "PPF", event_type: "CONTRIBUTION", trade_date: on(2010, 1, 5), amount: "500" },
        }}
        onClose={vi.fn()}
        onAddManualEvent={vi.fn()}
      />
    );
    const until = screen.getByLabelText(/Repeat every month until/);
    fireEvent.change(until, { target: { value: on(2020, 1, 5) } });
    expect((screen.getByRole("button", { name: /^Save/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(until, { target: { value: on(2019, 12, 5) } });
    expect((screen.getByRole("button", { name: "Save 120 transactions" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("keeps the type of an SGB interest payment", async () => {
    const save = vi.fn(async (_payload: ManualPayload) => undefined);
    render(
      <ManualEventPanel
        open
        pans={pans}
        prefill={{
          kind: "sgb", name: "SGB", isin: "", ticker: "", price: "",
          duplicate: { kind: "sgb", name: "SGB", event_type: "INTEREST", amount: "625" },
        }}
        onClose={vi.fn()}
        onAddManualEvent={save}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0]).toMatchObject({ event_type: "INTEREST", amount: "625" });
    expect(save.mock.calls[0][0]).not.toHaveProperty("more_dates");
  });
});

describe("ManualEventPanel foreign currency and dividend fields", () => {
  it("hides Indian catalog search for USD and sends currency and foreign dividend fields", async () => {
    const save = vi.fn(async (_payload: ManualPayload) => ({ account_label: "Manual · US" }));
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={save}
      />
    );
    expect(screen.getByLabelText(/Search NSE \/ AMFI catalog/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "USD" } });
    expect(screen.queryByLabelText(/Search NSE \/ AMFI catalog/)).toBeNull();

    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "DIVIDEND" } });
    expect(screen.getByLabelText("Payment date")).toBeTruthy();
    expect(screen.getByLabelText("Dividend amount ($)")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Apple Inc" },
    });
    fireEvent.change(screen.getByLabelText("Ticker (optional)"), {
      target: { value: "AAPL" },
    });
    fireEvent.change(screen.getByLabelText("Dividend amount ($)"), {
      target: { value: "25.50" },
    });
    fireEvent.change(screen.getByLabelText("Tax withheld ($)"), {
      target: { value: "6.38" },
    });
    fireEvent.change(screen.getByLabelText("Tax date"), {
      target: { value: on(2025, 8, 15) },
    });
    fireEvent.change(screen.getByLabelText("Tax country"), {
      target: { value: "US" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][0]).toMatchObject({
      currency: "USD",
      event_type: "DIVIDEND",
      amount: "25.50",
      foreign_tax_withheld: "6.38",
      dividend_tax_date: on(2025, 8, 15),
      dividend_tax_country: "US",
    });
  });

  it("locks the currency picker to INR for INR-only kinds", () => {
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={vi.fn()}
      />
    );
    const currency = screen.getByLabelText("Currency") as HTMLSelectElement;
    expect(currency.disabled).toBe(false);
    fireEvent.change(currency, { target: { value: "USD" } });
    expect(currency.value).toBe("USD");
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "epf" } });
    expect(currency.disabled).toBe(true);
    expect(currency.value).toBe("INR");
  });

  it("displays USD symbol for foreign search results and preserves USD currency on select", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => [
        {
          id: 99,
          kind: "equity",
          isin: "US0378331005",
          amfi_code: null,
          ticker: "AAPL",
          exchange: "NASDAQ",
          name: "Apple Inc",
          plan_type: null,
          currency: "USD",
          latest_price: "231.50",
        },
      ],
    }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      render(
        <ManualEventPanel
          open
          pans={pans}
          accounts={[]}
          onClose={vi.fn()}
          onAddManualEvent={vi.fn()}
        />
      );
      fireEvent.change(screen.getByLabelText(/Search NSE \/ AMFI catalog/), {
        target: { value: "AAPL" },
      });
      const resultBtn = await screen.findByRole("button", { name: /Apple Inc/ });
      expect(resultBtn.textContent).toContain("$231.50");
      expect(resultBtn.textContent).not.toContain("₹231.50");
      fireEvent.click(resultBtn);
      expect((screen.getByLabelText("Currency") as HTMLSelectElement).value).toBe("USD");
      expect((screen.getByLabelText("Price / NAV") as HTMLInputElement).value).toBe("231.50");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("ManualEventPanel employee purchase", () => {
  it("sends the employer's rupee value with a foreign purchase and never with a rupee one", async () => {
    const onAddManualEvent = vi.fn(async () => ({}));
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    const fill = () => {
      fireEvent.change(screen.getByLabelText("Instrument name"), { target: { value: "Acme Corp" } });
      fireEvent.change(screen.getByLabelText("Quantity"), { target: { value: "20" } });
      fireEvent.change(screen.getByLabelText("Price / NAV"), { target: { value: "85" } });
    };
    expect(screen.queryByLabelText(/Full market value per share/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "USD" } });
    fill();
    fireEvent.change(screen.getByLabelText(/Full market value per share/), {
      target: { value: "8620" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    const sent = (n: number) =>
      (onAddManualEvent.mock.calls[n] as unknown as [Record<string, unknown>])[0];
    expect(sent(0)).toMatchObject({
      event_type: "BUY",
      currency: "USD",
      quantity: "20",
      price: "85",
      employer_tax_inr_per_share: "8620",
    });

    // The next purchase must not inherit the last one's value.
    const next = screen.getByLabelText(/Full market value per share/) as HTMLInputElement;
    await waitFor(() => expect(next.value).toBe(""));
    fireEvent.change(next, { target: { value: "8620" } });
    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "INR" } });
    fill();
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(2));
    expect(sent(1)).not.toHaveProperty("employer_tax_inr_per_share");
  });
});

describe("ManualEventPanel RSU vest form", () => {
  it("submits net-share withheld and sell-to-cover USD RSU vests without JS-computed amount", async () => {
    const onAddManualEvent = vi.fn(async () => ({}));
    render(
      <ManualEventPanel
        open
        pans={pans}
        accounts={[]}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "RSU_VEST" } });
    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "USD" } });
    fireEvent.change(screen.getByLabelText("Instrument name"), { target: { value: "Acme Corp" } });
    fireEvent.change(screen.getByLabelText("Shares vested"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("Market value per share ($)"), {
      target: { value: "100.00" },
    });
    fireEvent.change(screen.getByLabelText(/Employer rupee value/), {
      target: { value: "8500.00" },
    });
    fireEvent.change(screen.getByLabelText("Tax at vest"), { target: { value: "withheld" } });
    fireEvent.change(screen.getByLabelText("Shares withheld for tax"), {
      target: { value: "14" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    const withheldPayload = (
      onAddManualEvent.mock.calls[0] as unknown as [Record<string, unknown>]
    )[0];
    expect(withheldPayload.event_type).toBe("RSU_VEST");
    expect(withheldPayload.currency).toBe("USD");
    expect(withheldPayload.vested_shares).toBe("40");
    expect(withheldPayload.withheld_shares).toBe("14");
    expect(withheldPayload.employer_tax_inr_per_share).toBe("8500.00");
    expect(withheldPayload.amount).toBeUndefined();
    expect(withheldPayload.quantity).toBeUndefined();

    // After save, RSU fields reset cleanly; fill out a sell-to-cover vest next
    expect((screen.getByLabelText("Tax at vest") as HTMLSelectElement).value).toBe("none");
    fireEvent.change(screen.getByLabelText("Instrument name"), { target: { value: "Acme Corp" } });
    fireEvent.change(screen.getByLabelText("Shares vested"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("Market value per share ($)"), {
      target: { value: "100.00" },
    });
    fireEvent.change(screen.getByLabelText("Tax at vest"), { target: { value: "sell_to_cover" } });
    fireEvent.change(screen.getByLabelText("Shares sold to cover"), { target: { value: "14" } });
    fireEvent.change(screen.getByLabelText("Cover sale price ($)"), {
      target: { value: "102.50" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save transaction" }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(2));
    const coverPayload = (
      onAddManualEvent.mock.calls[1] as unknown as [Record<string, unknown>]
    )[0];
    expect(coverPayload.vested_shares).toBe("40");
    expect(coverPayload.withheld_shares).toBeUndefined();
    expect(coverPayload.cover_sale_shares).toBe("14");
    expect(coverPayload.cover_sale_price).toBe("102.50");
    expect(coverPayload.cover_sale_date).toBeTruthy();
  });
});
