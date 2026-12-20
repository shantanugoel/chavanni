import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NpsChargeForm } from "./NpsChargeForm";
import type { NpsAccount, NpsHolding } from "./npsShared";

const accounts = [
  {
    id: 1,
    owner_pan: "ABCDE1234F",
    institution: "NPS Tier I",
    tier: "I",
    pran_masked: "******0041",
    locked: true,
    label: "NPS Tier I · ******0041",
  },
  {
    id: 2,
    owner_pan: "QQQQQ1111Q",
    institution: "NPS Tier I",
    tier: "I",
    pran_masked: "******0087",
    locked: true,
    label: "NPS Tier I · ******0087",
  },
] as unknown as NpsAccount[];

const holding = {
  instrument_id: 11,
  name: "Suryodaya Pension Fund NPS Scheme E Tier I",
  kind: "nps",
  owner_pans: ["ABCDE1234F", "QQQQQ1111Q"],
  nps_details: {
    scheme_code: "DEMOE001",
    pension_fund_manager: "Suryodaya Pension Fund",
    asset_class: "E",
    tier: "I",
    locked: true,
  },
} as unknown as NpsHolding;

afterEach(() => {
  vi.restoreAllMocks();
});

describe("NpsChargeForm accounts", () => {
  it("makes the user choose when several accounts hold the scheme and sends that account", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({}),
    }));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn(async () => undefined);
    const onError = vi.fn();
    render(
      <NpsChargeForm
        accounts={accounts}
        holdings={[holding]}
        onSaved={onSaved}
        onError={onError}
      />
    );
    const select = await screen.findByLabelText("Account") as HTMLSelectElement;
    expect(select.value).toBe("");
    expect(screen.getByRole("option", { name: "Select account…" })).toBeTruthy();
    const save = screen.getByRole("button", { name: "Save" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    // Nothing is posted until an account is chosen.
    fireEvent.change(screen.getByLabelText("Units cancelled"), { target: { value: "3" } });
    fireEvent.submit(save.closest("form") as HTMLFormElement);
    expect(fetchMock).not.toHaveBeenCalled();

    fireEvent.change(select, { target: { value: "2" } });
    expect(save.disabled).toBe(false);
    const form = select.closest("form") as HTMLFormElement;
    const fields = Array.from(form.querySelectorAll("select, input, button"));
    expect(fields.indexOf(select)).toBeLessThan(fields.indexOf(save));
    fireEvent.submit(form);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/nps/charges");
    const body = JSON.parse(String(init?.body));
    expect(body).toMatchObject({
      pan: "QQQQQ1111Q",
      account_id: "2",
      instrument_id: 11,
      quantity: "3",
      save_key: expect.any(String),
    });
    expect(onError).not.toHaveBeenCalled();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
  });

  it("uses the only account that holds the scheme without asking", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({}),
    }));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn(async () => undefined);
    render(
      <NpsChargeForm
        accounts={[accounts[0]]}
        holdings={[holding]}
        onSaved={onSaved}
        onError={vi.fn()}
      />
    );
    expect(screen.queryByLabelText("Account")).toBeNull();
    expect(screen.getByText(/Account:/).textContent).toContain("NPS Tier I · ******0041");
    fireEvent.change(screen.getByLabelText("Units cancelled"), { target: { value: "2" } });
    fireEvent.submit(screen.getByRole("button", { name: "Save" }).closest("form") as HTMLFormElement);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(init?.body))).toMatchObject({ pan: "ABCDE1234F", account_id: "1" });
  });
});
