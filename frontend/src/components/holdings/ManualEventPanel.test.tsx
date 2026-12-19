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
      "TRANSFER_IN",
      "TRANSFER_OUT",
    ]);
    fireEvent.change(kind, { target: { value: "custom" } });
    expect(options()).toEqual(["BUY", "SELL", "VALUATION", "TRANSFER_IN", "TRANSFER_OUT"]);
    expect(eventType.value).toBe("BUY");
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
