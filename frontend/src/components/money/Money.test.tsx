import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { formatIndianNumber, Money, ReturnBadge } from "./Money";

describe("Money formatting", () => {
  it("uses Indian grouping for exact rupee figures", () => {
    render(<Money value="42138560.00" privacy={false} />);
    expect(screen.getByText("₹4,21,38,560")).toBeTruthy();
    expect(formatIndianNumber(1234567.8, { decimals: 2 })).toBe("12,34,567.80");
  });

  it("uses compact lakh and crore labels for Overview figures", () => {
    const { rerender } = render(<Money value="1250000" privacy={false} compact />);
    expect(screen.getByText("₹12.50 L")).toBeTruthy();
    rerender(<Money value="42138560" privacy={false} compact />);
    expect(screen.getByText("₹4.21 Cr")).toBeTruthy();
  });

  it("shows signed changes with arrow and percentage", () => {
    render(<Money value="12430" privacy={false} signed showArrow pct="2.4" />);
    expect(screen.getByText("▲ +₹12,430 (+2.4%)")).toBeTruthy();
  });

  it("shows unknown or unavailable amounts as an em dash, never zero", () => {
    const { rerender } = render(<Money value={null} privacy={false} />);
    expect(screen.getByText("—").getAttribute("title")).toBe("Price or value unavailable");
    rerender(<Money value={undefined} privacy={false} />);
    expect(screen.getByText("—")).toBeTruthy();
    rerender(<Money value={"not-a-number"} privacy={false} />);
    expect(screen.getByText("—")).toBeTruthy();
  });

  it("hides every rupee amount in privacy mode but keeps the percentage", () => {
    render(<Money value="1234" privacy={true} signed showArrow pct="2.4" />);
    const hidden = screen.getByLabelText("amount hidden");
    expect(hidden.textContent).toBe("▲ ₹ ••••• (+2.4%)");
    expect(hidden.textContent).not.toContain("1,234");
  });
});

describe("ReturnBadge", () => {
  it("labels returns with their kind and shows the direction with a glyph", () => {
    const { container, rerender } = render(<ReturnBadge kind="TWR" ratePct="12.34" />);
    expect(container.textContent).toContain("▲ +12.3% p.a.");
    expect(container.textContent).toContain("TWR · portfolio");
    rerender(<ReturnBadge kind="XIRR" ratePct="-5" annualised={false} compact />);
    expect(container.textContent).toBe("▼ −5.0%");
  });

  it("shows an em dash for an unknown return, or Left out with its explanation", () => {
    const { rerender } = render(<ReturnBadge kind="XIRR" ratePct={null} />);
    expect(screen.getByText("—")).toBeTruthy();
    rerender(
      <ReturnBadge
        kind="XIRR"
        ratePct={null}
        leftOutNote="Left out of returns: a sale has no known price."
      />
    );
    const leftOut = screen.getByLabelText(
      "XIRR left out. Left out of returns: a sale has no known price."
    );
    expect(leftOut.textContent).toBe("Left out");
  });
});
