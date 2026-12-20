import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { HoldingEventEditForm } from "./HoldingEventEditForm";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];
type EventFormValues = Parameters<typeof HoldingEventEditForm>[0]["evDraft"];

const baseEvent = {
  id: 5,
  event_type: "BUY",
  trade_date: "2026-4-10",
  quantity: "10",
  price: "100",
  amount: "1000",
  fees: "0",
  instrument_name: "Made Up Ltd",
};

function detailWithPrice(price: string): HoldingDetailResponse {
  return {
    holding: { kind: "equity" },
    events: [{ ...baseEvent, price, amount: String(10 * Number(price)) }],
  } as unknown as HoldingDetailResponse;
}

describe("HoldingEventEditForm retry after a refresh", () => {
  it("sends the same change payload again when the refreshed row already shows it", async () => {
    const onEditEvent = vi
      .fn()
      .mockRejectedValueOnce(new Error("Chavanni can't be reached."))
      .mockResolvedValueOnce(undefined);
    const draft: EventFormValues = {
      event_type: "BUY",
      trade_date: "2026-4-10",
      quantity: "10",
      price: "105",
      amount: "1050",
      fees: "0",
      employee_amount: "",
      employer_amount: "",
      taxable_corpus: "",
    };
    const props = {
      detail: detailWithPrice("100"),
      editingEvId: 5 as number | null,
      evDraft: draft,
      setEvDraft: vi.fn(),
      mutBusy: false,
      setMutBusy: vi.fn(),
      setMutErr: vi.fn(),
      editShortfall: null,
      setEditShortfall: vi.fn(),
      onEditEvent,
      setEditingEvId: vi.fn(),
    };
    const view = render(<HoldingEventEditForm {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onEditEvent).toHaveBeenCalledTimes(1));
    // A data refresh puts the already-saved value on the row while the form stays open.
    view.rerender(<HoldingEventEditForm {...props} detail={detailWithPrice("105")} />);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onEditEvent).toHaveBeenCalledTimes(2));
    const first = onEditEvent.mock.calls[0][1] as Record<string, unknown>;
    const second = onEditEvent.mock.calls[1][1] as Record<string, unknown>;
    expect(second.price).toBe("105");
    expect(second.amount).toBe("1050");
    expect(second.save_key).toBe(first.save_key);
  });
});
