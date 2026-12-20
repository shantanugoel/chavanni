import { render } from "@testing-library/react";
import type { components } from "../../api/schema";
import { describe, expect, it } from "vitest";
import { HoldingDetailDangerZone } from "./HoldingDetailDangerZone";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

function renderZone(ignoreOnImport: boolean) {
  const detail = {
    events: [],
    holding: { name: "Test Ltd" },
  } as unknown as HoldingDetailResponse;
  return render(
    <HoldingDetailDangerZone
      detail={detail}
      dangerOpen
      setDangerOpen={() => {}}
      removeConfirmOpen
      setRemoveConfirmOpen={() => {}}
      ignoreOnImport={ignoreOnImport}
      setIgnoreOnImport={() => {}}
      mutBusy={false}
      setMutBusy={() => {}}
      setMutErr={() => {}}
      onRemoveInstrument={async () => {}}
    />
  );
}

describe("HoldingDetailDangerZone", () => {
  it("says removed rows do not come back on re-import and how to get them back", () => {
    const { container } = renderZone(false);
    const text = container.textContent ?? "";
    expect(text).toContain("Already imported");
    expect(text).toContain("do not come back");
    expect(text).toContain("every import that holds these rows");
    expect(text).toContain("Import history");
    expect(text).toContain("by hand");
  });

  it("says where to restore an ignored holding", () => {
    const { container } = renderZone(true);
    const text = container.textContent ?? "";
    expect(text).toContain("Ignored Instruments");
    expect(text).toContain("import the files again");
  });
});
