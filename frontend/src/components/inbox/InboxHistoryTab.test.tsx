import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../../lib/api";
import type { InboxImportState } from "../../hooks/useInboxImport";
import type { BatchItem } from "../../lib/inbox";
import { InboxHistoryTab } from "./InboxHistoryTab";

const imports = [
  {
    id: 7,
    filename: "statement.csv",
    source_kind: "zerodha_tradebook",
    parser_version: "zerodha-v2",
    imported_at: new Date(2026, 0, 5).toISOString(),
    status: "committed",
    event_count: 2,
    transcribed_by_agent: false,
    auto_applied: false,
    producer_label: null,
    rows_not_added: [],
  },
];

function state(overrides: Partial<InboxImportState> = {}): InboxImportState {
  return {
    batchItems: [],
    error: null,
    setError: () => {},
    undoResult: null,
    setUndoResult: () => {},
    startReread: vi.fn().mockResolvedValue({
      preview_token: "t",
      filename: "statement.csv",
    }),
    ...overrides,
  } as unknown as InboxImportState;
}

const noLostEdits = () => Promise.resolve([]);

/** The tab with the parent's part of the state, so a click shows what the person would see. */
function Harness({
  overrides = {},
  onEditsLostByReverse = noLostEdits,
  onReverseImport = vi.fn(),
}: {
  overrides?: Partial<InboxImportState>;
  onEditsLostByReverse?: React.ComponentProps<typeof InboxHistoryTab>["onEditsLostByReverse"];
  onReverseImport?: React.ComponentProps<typeof InboxHistoryTab>["onReverseImport"];
}) {
  const [error, setError] = useState<string | null>(null);
  return (
    <InboxHistoryTab
      s={state({ error, setError, ...overrides })}
      privacy={false}
      imports={imports}
      onEditsLostByReverse={onEditsLostByReverse}
      onReverseImport={onReverseImport}
    />
  );
}

describe("InboxHistoryTab", () => {
  it("names the hand edits a reverse would lose before it can be confirmed", async () => {
    const onReverseImport = vi.fn();
    const message = "Your edit to Reliance would be lost.";
    render(
      <Harness
        onEditsLostByReverse={async () => [
          { kind: "edit", instrument: "Reliance", account: "Demo", message },
        ]}
        onReverseImport={onReverseImport}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Reverse" }));
    expect((await screen.findByRole("alert")).textContent).toContain(message);
    expect(onReverseImport).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(message)).toBeNull();
  });

  it("masks amounts in the lost edits and in what an undo decided in privacy mode", async () => {
    const decided = {
      import_file_id: 7,
      filename: "statement.csv",
      instrument: "Demo PPF",
      kind: "replaced",
      what_was_done: "Demo PPF: a contribution of ₹1,00,000.00 replaced one of ₹1,20,000.00.",
      if_wrong: "If both ₹1,00,000.00 and ₹1,20,000.00 are real, import it again.",
    };
    render(
      <InboxHistoryTab
        s={state({
          undoResult: { reversed_events: 1, restored_events: 1, decisions: [decided] },
        })}
        imports={imports}
        privacy
        onEditsLostByReverse={async () => [
          {
            kind: "delete",
            instrument: "Demo PPF",
            account: "Demo Bank",
            message: "You deleted Demo PPF on 2024-04-05 (₹50,000.00).",
          },
        ]}
        onReverseImport={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Reverse" }));
    expect((await screen.findByRole("alert")).textContent).toContain("on 2024-04-05 (₹••••).");
    const undone = screen.getByRole("status").textContent ?? "";
    expect(undone).toContain("a contribution of ₹•••• replaced one of ₹••••.");
    expect(undone).toContain("If both ₹•••• and ₹•••• are real");
    expect(document.body.textContent).not.toMatch(/₹\s*[\d,]/);
  });

  it("masks amounts in the rows a file didn't add in privacy mode", () => {
    render(
      <InboxHistoryTab
        s={state()}
        imports={[{ ...imports[0], rows_not_added: ["Credit Interest of $123.45 was not added."] }]}
        privacy
        onEditsLostByReverse={noLostEdits}
        onReverseImport={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "1 row not added" }));
    expect(screen.getByText("Credit Interest of $•••• was not added.")).toBeTruthy();
  });

  it("does not offer to confirm a reverse that would be refused", async () => {
    render(
      <Harness onEditsLostByReverse={() => Promise.reject(new Error("Undo the later import first."))} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Reverse" }));
    expect(await screen.findByText("Undo the later import first.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reverse import" })).toBeNull();
  });

  it("asks before reading a file again replaces files still under review", async () => {
    const startReread = vi.fn().mockResolvedValue({});
    const waiting = { id: "x", preview: null, commitResult: null } as unknown as BatchItem;
    render(<Harness overrides={{ startReread, batchItems: [waiting] }} />);
    fireEvent.click(screen.getByRole("button", { name: "Read this file again" }));
    expect(startReread).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Replace them" }));
    await waitFor(() => expect(startReread).toHaveBeenCalledWith(7, undefined));
  });

  it("shows what an undo did and that accounts and instruments stay", async () => {
    const onReverseImport = vi.fn().mockResolvedValue({
      reversed_events: 3,
      restored_events: 1,
      decisions: [
        {
          import_file_id: 7,
          filename: "statement.csv",
          instrument: "Reliance Industries",
          kind: "units_added",
          what_was_done: "Added 5 units with cost unknown.",
          if_wrong: "Edit or delete the row in Holdings → Ledger events.",
        },
      ],
    });
    let current = state();
    const { rerender } = render(
      <InboxHistoryTab
        s={current}
        privacy={false}
        imports={imports}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={onReverseImport}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Reverse" }));
    fireEvent.click(await screen.findByRole("button", { name: "Reverse import" }));
    await waitFor(() => expect(onReverseImport).toHaveBeenCalledWith(7));
    const result = await onReverseImport.mock.results[0].value;
    current = state({ undoResult: result });
    rerender(
      <InboxHistoryTab
        s={current}
        privacy={false}
        imports={imports}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={onReverseImport}
      />
    );
    const status = screen.getByRole("status");
    expect(status.textContent).toContain("3 events reversed");
    expect(status.textContent).toContain("1 event restored");
    expect(status.textContent).toContain("Added 5 units with cost unknown.");
    expect(status.textContent).toContain("People, accounts and instruments");
    expect(status.textContent).toContain("stay");
  });

  it("offers Read this file again and asks for a locked PDF password", async () => {
    const passwordError = new ApiError(
      400,
      "Incorrect or missing CAS PDF password. Enter the password or save it in Settings.",
      "Incorrect or missing CAS PDF password. Enter the password or save it in Settings.",
      null
    );
    const startReread = vi
      .fn()
      .mockRejectedValueOnce(passwordError)
      .mockResolvedValueOnce({ preview_token: "t", filename: "statement.csv" });
    const onShowUpload = vi.fn();
    render(
      <InboxHistoryTab
        s={state({ startReread })}
        privacy={false}
        imports={imports}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={vi.fn()}
        onShowUpload={onShowUpload}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Read this file again" }));
    await waitFor(() => expect(startReread).toHaveBeenCalledWith(7, undefined));
    const input = await screen.findByLabelText("PDF password for statement.csv");
    fireEvent.change(input, { target: { value: "SECRET123" } });
    fireEvent.click(screen.getByRole("button", { name: "Read with password" }));
    await waitFor(() => expect(startReread).toHaveBeenCalledWith(7, "SECRET123"));
    await waitFor(() => expect(onShowUpload).toHaveBeenCalled());
  });

  it("says when the saved file is missing and does not open a preview", async () => {
    const missing = new ApiError(
      400,
      "The saved file for import #7 (statement.csv) is no longer in the imports folder.",
      "The saved file for import #7 (statement.csv) is no longer in the imports folder.",
      null
    );
    const startReread = vi.fn().mockRejectedValueOnce(missing);
    const setError = vi.fn();
    render(
      <InboxHistoryTab
        s={state({ startReread, setError })}
        privacy={false}
        imports={imports}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Read this file again" }));
    await waitFor(() => expect(setError).toHaveBeenCalledWith(missing.message));
  });

  it("shows Auto-applied badge with producer label for auto-applied CAS imports", () => {
    render(
      <InboxHistoryTab
        s={state()}
        privacy={false}
        imports={[
          {
            ...imports[0],
            id: 9,
            filename: "cams_cas.pdf",
            source_kind: "cas_cams",
            auto_applied: true,
            producer_label: "Email CAS",
          },
        ]}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={vi.fn()}
      />
    );
    expect(screen.getByText("Auto-applied · Email CAS")).toBeTruthy();
  });

  it("keeps the rows that weren't added openable, with PANs masked", () => {
    render(
      <InboxHistoryTab
        s={state()}
        privacy={false}
        imports={[
          {
            ...imports[0],
            source_kind: "schwab_brokerage",
            rows_not_added: ["2025-06-13 Stock Split ACME was not added.", "Row of ABCDE1234F."],
          },
        ]}
        onEditsLostByReverse={noLostEdits}
        onReverseImport={vi.fn()}
      />
    );
    const toggle = screen.getByRole("button", { name: "2 rows not added" });
    expect(screen.queryByText(/Stock Split ACME/)).toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText(/Stock Split ACME/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("ABCDE1234F");
  });
});
