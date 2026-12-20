import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ApiError } from "../../lib/api";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { ManualEventPanel } from "./ManualEventPanel";

type PanDto = components["schemas"]["PanDto"];

const pans = [
  { pan: "ABCDE1234F", pan_id: "p1", label: "Primary", is_primary: true },
  { pan: "QQQQQ1111Q", pan_id: "p2", label: "Member", is_primary: false },
] as unknown as PanDto[];

describe("ManualEventPanel", () => {
  it("says which account the entry was saved in using the API answer", async () => {
    const onAddManualEvent = vi.fn(
      async (_payload: Record<string, string | boolean>) => ({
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
    fireEvent.change(screen.getByLabelText("Instrument name"), {
      target: { value: "Made Up Fund" },
    });
    fireEvent.change(screen.getByLabelText("Asset kind"), { target: { value: "mutual_fund" } });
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
