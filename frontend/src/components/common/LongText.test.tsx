import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { LongText } from "./LongText";

describe("LongText", () => {
  it("shows short text whole, with nothing to press", () => {
    render(<LongText text="Import the file for 2019." />);
    expect(screen.getByText("Import the file for 2019.")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("opens long text in one press", async () => {
    const text = Array.from({ length: 60 }, (_, i) => `vest ${i}`).join(", ");
    render(<LongText text={text} />);
    expect(screen.getByText(text).className).toContain("line-clamp-3");
    await userEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(screen.getByText(text).className).not.toContain("line-clamp-3");
    expect(screen.getByRole("button", { name: "Show less" }).getAttribute("aria-expanded")).toBe("true");
  });
});
