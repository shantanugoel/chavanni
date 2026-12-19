import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PageLoadErrorBoundary } from "./PageLoadError";

function Broken(): React.ReactNode {
  throw new Error("Failed to fetch dynamically imported module");
}

describe("PageLoadErrorBoundary", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows a panel load error inside the slide-over panel with a close button", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <PageLoadErrorBoundary resetKey="panel-1" panel={{ title: "Holding details", onClose }}>
        <Broken />
      </PageLoadErrorBoundary>
    );
    const panel = screen.getByRole("complementary", { name: "Holding details" });
    expect(panel.contains(screen.getByRole("alert"))).toBe(true);
    expect(screen.getByRole("button", { name: "Reload page" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Close panel" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shows a page load error inline when no panel is configured", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <PageLoadErrorBoundary resetKey="overview">
        <Broken />
      </PageLoadErrorBoundary>
    );
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.getByText("This page could not be loaded")).toBeTruthy();
  });
});
