import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { leavePanel, RightPanel } from "./RightPanel";

const QUESTION = "Close without saving?";

function open(children: React.ReactNode) {
  const onClose = vi.fn();
  render(
    <RightPanel open title="Add transaction" onClose={onClose}>
      {children}
    </RightPanel>
  );
  return onClose;
}

const form = (
  <form>
    <input aria-label="Units" defaultValue="10" />
    <input aria-label="Find" type="search" />
  </form>
);

describe("RightPanel with typed text", () => {
  it("asks on Escape, keeps the text and the place, and closes only on Discard", async () => {
    const onClose = open(form);
    const units = screen.getByLabelText<HTMLInputElement>("Units");
    await userEvent.type(units, "5");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("alertdialog", { name: QUESTION })).toBeTruthy();
    expect(onClose).not.toHaveBeenCalled();

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(units.value).toBe("105");
    expect(document.activeElement).toBe(units);

    await userEvent.click(screen.getByRole("button", { name: "Close panel" }));
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("does not ask when nothing would be lost", async () => {
    const onClose = open(form);
    await userEvent.type(screen.getByLabelText("Units"), "5{Backspace}");
    await userEvent.type(screen.getByLabelText("Find"), "infosys");
    await userEvent.click(screen.getByRole("button", { name: "Close panel" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("asks when something else in the app would close the panel", async () => {
    open(form);
    const leave = vi.fn();
    await userEvent.clear(screen.getByLabelText("Units"));
    await act(async () => {
      leavePanel(leave);
    });
    expect(leave).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(leave).toHaveBeenCalledOnce();
  });
});
