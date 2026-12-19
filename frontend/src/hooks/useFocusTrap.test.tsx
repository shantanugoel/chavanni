import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useFocusTrap } from "./useFocusTrap";

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
    { width: 10, height: 10 } as DOMRect,
  ] as unknown as DOMRectList);
});

const flushTimer = async () => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 5));
  });
};

function TwoTraps({
  panelOpen,
  paletteOpen,
  onClosePanel,
  onClosePalette,
}: {
  panelOpen: boolean;
  paletteOpen: boolean;
  onClosePanel: () => void;
  onClosePalette: () => void;
}) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const paletteRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  useFocusTrap(panelOpen, panelRef, onClosePanel);
  useFocusTrap(paletteOpen, paletteRef, onClosePalette, { initialFocusRef: inputRef });
  return (
    <div>
      {panelOpen && (
        <div ref={panelRef} tabIndex={-1}>
          <button type="button">Panel first</button>
          <button type="button">Panel last</button>
        </div>
      )}
      {paletteOpen && (
        <div ref={paletteRef} tabIndex={-1}>
          <input ref={inputRef} aria-label="Palette search" />
          <button type="button">Palette item</button>
        </div>
      )}
    </div>
  );
}

describe("useFocusTrap", () => {
  it("lets only the topmost trap handle Tab and Escape", async () => {
    const user = userEvent.setup();
    const onClosePanel = vi.fn();
    const onClosePalette = vi.fn();
    const view = render(
      <TwoTraps
        panelOpen
        paletteOpen={false}
        onClosePanel={onClosePanel}
        onClosePalette={onClosePalette}
      />
    );
    await flushTimer();
    expect(document.activeElement?.textContent).toBe("Panel first");

    view.rerender(
      <TwoTraps
        panelOpen
        paletteOpen
        onClosePanel={onClosePanel}
        onClosePalette={onClosePalette}
      />
    );
    await flushTimer();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Palette search");
    for (let i = 0; i < 6; i += 1) {
      await user.tab();
      expect(document.activeElement).toBeTruthy();
      expect(
        screen.getByLabelText("Palette search").closest('[role="dialog"], div')?.parentElement
      ).toBeTruthy();
      const inPalette =
        document.activeElement?.getAttribute("aria-label") === "Palette search" ||
        document.activeElement?.textContent === "Palette item";
      expect(inPalette).toBe(true);
    }
    await user.keyboard("{Escape}");
    expect(onClosePalette).toHaveBeenCalledTimes(1);
    expect(onClosePanel).not.toHaveBeenCalled();

    view.rerender(
      <TwoTraps
        panelOpen
        paletteOpen={false}
        onClosePanel={onClosePanel}
        onClosePalette={onClosePalette}
      />
    );
    await act(async () => {
      await user.keyboard("{Escape}");
    });
    expect(onClosePanel).toHaveBeenCalledTimes(1);
  });

  it("in non-modal mode leaves focus on the page, does not trap Tab, and still closes on Escape", async () => {
    const outside = document.createElement("button");
    outside.textContent = "Outside";
    document.body.appendChild(outside);
    outside.focus();
    const onClose = vi.fn();
    function NonModal() {
      const ref = useRef<HTMLDivElement | null>(null);
      useFocusTrap(true, ref, onClose, { nonModal: true });
      return (
        <div ref={ref} tabIndex={-1}>
          <button type="button">Inside</button>
        </div>
      );
    }
    try {
      render(<NonModal />);
      await flushTimer();
      expect(document.activeElement).toBe(outside);
      const tab = new KeyboardEvent("keydown", {
        key: "Tab",
        bubbles: true,
        cancelable: true,
      });
      window.dispatchEvent(tab);
      expect(tab.defaultPrevented).toBe(false);
      fireEvent.keyDown(window, { key: "Escape" });
      expect(onClose).toHaveBeenCalledTimes(1);
    } finally {
      outside.remove();
    }
  });
});
