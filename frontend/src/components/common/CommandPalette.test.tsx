import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { CommandPalette } from "./CommandPalette";

type HoldingDto = components["schemas"]["HoldingDto"];

afterEach(() => vi.unstubAllGlobals());

function open(searchHits: unknown[] = [], holdings: Partial<HoldingDto>[] = []) {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(searchHits))));
  const onNavigate = vi.fn();
  const nothing = vi.fn();
  render(
    <CommandPalette
      open
      onClose={nothing}
      shortcutsOpen={false}
      onCloseShortcuts={nothing}
      pans={[]}
      selectedPan=""
      privacy={false}
      holdings={holdings as HoldingDto[]}
      onNavigate={onNavigate}
      onSelectPan={nothing}
      onOpenManual={nothing}
      onSyncAll={nothing}
      onTogglePrivacy={nothing}
    />
  );
  return { onNavigate, field: screen.getByRole("textbox") };
}

describe("quick jump", () => {
  it.each([
    ["import", "/inbox?tab=upload"],
    ["inbox", "/inbox"],
    ["settings", "/settings"],
    ["alert", "/inbox?tab=alerts"],
    ["webhook", "/inbox?tab=alerts"],
    ["plugin", "/settings?tab=extensions"],
    ["broker recipe", "/settings?tab=extensions"],
    ["token", "/settings?tab=mcp"],
    ["general", "/settings?tab=general"],
    ["theme", "/settings?tab=general"],
    ["margin notes", "/overview"],
    ["restore", "/settings?tab=system"],
    ["backup restore", "/settings?tab=system"],
  ])("%s, then Enter, opens %s", async (words, path) => {
    const { onNavigate, field } = open();
    await userEvent.type(field, words);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(onNavigate).toHaveBeenCalledWith(path);
  });

  it("finds a share by its ticker when only the name is shown", async () => {
    const hit = { id: 7, kind: "equity", name: "HDFC BANK LTD", isin: "INE040A01034", ticker: "HDFCBANK" };
    const held = { instrument_id: 8, kind: "equity", name: "Infosys Ltd", isin: "INE009A01021", ticker: "INFY" };
    const { onNavigate, field } = open([hit], [held]);
    await userEvent.type(field, "infy");
    expect(screen.getByRole("button", { name: /Infosys Ltd/ })).toBeTruthy();
    await userEvent.clear(field);
    await userEvent.type(field, "hdfcbank");
    await userEvent.click(await screen.findByRole("button", { name: /HDFC BANK LTD/ }));
    expect(onNavigate).toHaveBeenCalledWith("/holdings?instrument=7");
  });

  it("drops results for an earlier search while the next ones load", async () => {
    const hit = { id: 7, kind: "equity", name: "HDFC BANK LTD", isin: "INE040A01034", ticker: "HDFCBANK" };
    const { field } = open([hit]);
    await userEvent.type(field, "hdfcbank");
    expect(await screen.findByRole("button", { name: /HDFC BANK LTD/ })).toBeTruthy();
    fireEvent.change(field, { target: { value: "zerodha tradebook" } });
    expect(screen.queryByRole("button", { name: /HDFC BANK LTD/ })).toBeNull();
  });
});
