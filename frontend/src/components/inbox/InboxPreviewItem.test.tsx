import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import type { BatchItem, DiffFilter } from "../../lib/inbox";
import { InboxPreviewItem } from "./InboxPreviewItem";
import { UnknownFileGuidance } from "./UnknownFileGuidance";

type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];

function batchItem(reason: string): BatchItem {
  const preview = {
    new_count: 0,
    duplicate_count: 0,
    conflict_count: 1,
    settles_count: 0,
    question_count: 0,
    diff_events: [
      {
        row_index: 0,
        status: "conflict",
        reason,
        account_key: "acc",
        account_label: "Zerodha · ZRD-01",
        instrument_key: "INE040A01034",
        instrument_name: "HDFC Bank Ltd",
        isin: "INE040A01034",
        event_type: "BUY",
        trade_date: "2026" + "-04-10",
        quantity: "10",
        price: "1750.00",
        amount: "17500.00",
        fees: "18.00",
        settled_quantity: "0.0000",
      },
    ],
    depository_groups: [],
    settled_depository: [],
    warnings: [],
  } as unknown as ImportPreviewResponse;
  return {
    id: "file-1",
    file: new File(["a"], "tradebook.csv", { type: "text/csv" }),
    preview,
    error: null,
    conflictResolutions: {},
    depositoryAnswers: {},
    commitResult: null,
    commitError: null,
  };
}

const noop = () => {};
const setDiffFilter: React.Dispatch<React.SetStateAction<Record<string, DiffFilter>>> = () => {};

describe("InboxPreviewItem commit locking", () => {
  it("disables conflict resolution while a commit is running", () => {
    render(
      <InboxPreviewItem
        item={batchItem("Equal old row")}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
        commitBusy
      />
    );
    expect(
      (screen.getByLabelText("Conflict resolution for row 0") as HTMLSelectElement).disabled
    ).toBe(true);
  });
});

describe("InboxPreviewItem privacy", () => {
  const reason =
    "Existing row has amount ₹1000.00 (₹0.01 per unit); compare with ₹39.78 and $240.00.";

  it("masks every amount in a conflict reason when privacy mode is on", () => {
    const { container } = render(
      <InboxPreviewItem
        item={batchItem(reason)}
        privacy
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("₹••••");
    expect(text).not.toMatch(/₹\s*[\d,]/);
    expect(text).not.toContain("1000.00");
    expect(text).not.toContain("0.01");
    expect(text).not.toContain("39.78");
    expect(text).toContain("$••••");
    expect(text).not.toContain("240.00");
  });

  it("masks every amount in the parser notices when privacy mode is on", () => {
    const item = batchItem("New transaction");
    item.preview!.warnings = [
      "Skipped orphan tax withholding for ORPHAN INC ($37.42).",
      "Statement total is ₹1,25,430.50.",
    ];
    const { container } = render(
      <InboxPreviewItem
        item={{ ...item }}
        privacy
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("for ORPHAN INC ($••••).");
    expect(text).toContain("Statement total is ₹••••.");
    expect(text).not.toMatch(/37\.42|1,25,430/);
  });

  it("shows the full conflict reason when privacy mode is off", () => {
    const { container } = render(
      <InboxPreviewItem
        item={batchItem(reason)}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    expect(container.textContent).toContain(reason);
  });

  it("explains where removed rows can be brought back when a file is already imported", () => {
    const item = batchItem(reason);
    (item.preview as unknown as { already_imported: boolean }).already_imported = true;
    const { container } = render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("already imported");
    expect(text).toContain("Remove holding");
    expect(text).toContain("every import that holds those rows");
    expect(text).toContain("Inbox → History");
    expect(text).toContain("by hand");
  });
});


describe("UnknownFileGuidance", () => {
  it("shows the file kind, masked columns and what to download instead", () => {
    const { container } = render(
      <UnknownFileGuidance
        info={{
          code: "unknown_file",
          message: "This looks like a Groww export.",
          file_kind: "csv",
          file_kind_label: "CSV file",
          brand: "Groww",
          columns: ["Order Date", "Account ******234F"],
          other_columns: 2,
          supported_formats: [
            { name: "Chavanni CSV", format: "CSV", download: "Download the template" },
          ],
          recommended_downloads: [
            { name: "Chavanni CSV", format: "CSV", download: "Download the template" },
          ],
        }}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("Groww");
    expect(text).toContain("Order Date");
    expect(text).toContain("Account ******234F");
    expect(text).toContain("and 2 others");
    expect(text).toContain("Chavanni CSV");
    expect(text).toContain("Download the template");
  });
});

describe("InboxPreviewItem column mapping refusal", () => {
  it("shows the matching button on a status refusal so the named step is offered", () => {
    const item: BatchItem = {
      ...batchItem("status"),
      preview: null,
      error: "Zerodha tradebook line 2: the status 'Partly filled' is not known.",
      mappingOffer: {
        code: "column_mapping_suggested",
        message: "Zerodha tradebook line 2: the status 'Partly filled' is not known.",
        can_match_columns: true,
      },
    };
    render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
        previewWithMapping={vi.fn(async () => ({}) as never)}
      />
    );
    expect(screen.getByText(/Partly filled/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Match the columns yourself" })).toBeTruthy();
  });
});

describe("own-demat question and batch re-preview notice", () => {
  it("marks the suggested answer without preselecting it", async () => {
    const item = batchItem("no conflicts");
    const preview = item.preview as unknown as {
      new_count: number;
      conflict_count: number;
      question_count: number;
      diff_events: unknown[];
      depository_groups: unknown[];
    };
    preview.new_count = 0;
    preview.conflict_count = 0;
    preview.question_count = 1;
    preview.diff_events = [];
    preview.depository_groups = [
      {
        group_key: "g1",
        pan: "******234F",
        instrument_key: "INE040A01034",
        instrument_name: "HDFC Bank Ltd",
        isin: "INE040A01034",
        row_indices: [0],
        add_units: "4.0000",
        skip_units: "0.0000",
        question_kind: "credit",
        needs_answer: true,
        reason:
          "This file adds 4 units of HDFC Bank Ltd from your demat CDSL · IN30123411112222. Skip keeps the units with their cost; Add would count them twice because they are already in the records.",
        has_broker_trades: true,
        question_prompt: "Choose Add or Skip.",
        suggested_answer: "skip",
      },
    ];
    item.depositoryAnswers = {};
    const { container } = render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const select = screen.getByRole("combobox", { name: /^Depository answer for/ });
    expect(select.textContent).toContain("Choose");
    await userEvent.click(select);
    const options = (await screen.findAllByRole("option")).map((o) => o.textContent ?? "");
    const skip = options.find((text) => text.startsWith("Skip")) ?? "";
    const add = options.find((text) => text.startsWith("Add")) ?? "";
    expect(skip).toContain("suggested");
    expect(add).not.toContain("suggested");
    expect(container.textContent).toContain("CDSL · IN30123411112222");
  });

  it.each([
    [true, "Add as transfer in (keeps its recorded cost)"],
    [false, "Add as transfer in (cost unknown)"],
  ])("labels Add by whether the credit keeps its cost (%s)", async (keepsCost, label) => {
    const item = batchItem("no conflicts");
    const preview = item.preview as unknown as { diff_events: unknown[]; depository_groups: unknown[] };
    preview.diff_events = [];
    preview.depository_groups = [
      {
        group_key: "g1",
        pan: null,
        instrument_key: "INE040A01034",
        instrument_name: "HDFC Bank Ltd",
        isin: "INE040A01034",
        row_indices: [0],
        add_units: "4.0000",
        skip_units: "0.0000",
        question_kind: "credit",
        needs_answer: true,
        reason: "This file adds 4 units.",
        has_broker_trades: true,
        question_prompt: "Choose Add or Skip.",
        suggested_answer: null,
        add_keeps_cost: keepsCost,
      },
    ];
    render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    await userEvent.click(screen.getByRole("combobox"));
    expect(await screen.findByRole("option", { name: label })).toBeTruthy();
  });

  it("shows the batch re-preview notice as plain status text", () => {
    const item = batchItem("no conflicts");
    item.previewNotice =
      "A file you just imported changed what this one adds. Check it and press Commit again.";
    render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const notice = screen.getByRole("status");
    expect(notice.textContent).toBe(
      "A file you just imported changed what this one adds. Check it and press Commit again."
    );
  });
});

describe("UnknownFileGuidance for a damaged PDF", () => {
  it("says it looks damaged and to download it again", () => {
    const { container } = render(
      <UnknownFileGuidance
        info={{
          code: "unknown_file",
          message:
            "This looks like a damaged PDF document. It looks damaged or incomplete. Download it again.",
          file_kind: "damaged_pdf",
          file_kind_label: "damaged PDF document",
          brand: null,
          columns: [],
          supported_formats: [],
          recommended_downloads: [],
        }}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("damaged");
    expect(text).toContain("Download it again");
    expect(text).not.toContain("does not look like a CAMS");
  });
});

describe("UnknownFileGuidance for a PDF", () => {
  it("does not show the column-headings message for a PDF", () => {
    const { container } = render(
      <UnknownFileGuidance
        info={{
          code: "unknown_file",
          message: "This looks like a PDF document.",
          file_kind: "pdf",
          file_kind_label: "PDF document",
          brand: null,
          columns: [],
          supported_formats: [],
          recommended_downloads: [],
        }}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("does not look like a CAMS/KFintech/MFCentral or NSDL/CDSL CAS statement");
    expect(text).not.toContain("No column headings were found");
  });

  it("says a locked PDF is locked and does not mention column headings", () => {
    const { container } = render(
      <UnknownFileGuidance
        info={{
          code: "unknown_file",
          message: "This looks like a locked PDF document.",
          file_kind: "locked_pdf",
          file_kind_label: "locked PDF document",
          brand: null,
          columns: [],
          supported_formats: [],
          recommended_downloads: [],
        }}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("It is locked with a password");
    expect(text).not.toContain("No column headings were found");
  });
});

describe("InboxPreviewItem for a file that is already imported", () => {
  const imported = () => {
    const item = batchItem("Similar row");
    item.preview = { ...item.preview!, already_imported: true, existing_import_id: 7 };
    return item;
  };
  const show = (props: Partial<React.ComponentProps<typeof InboxPreviewItem>>) =>
    render(
      <InboxPreviewItem
        item={imported()}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
        {...props}
      />
    );

  it("offers a reread instead of a choice that would do nothing", async () => {
    const onReadAgain = vi.fn();
    show({ onReadAgain });
    expect(screen.queryByRole("combobox", { name: /Conflict resolution/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Read this file again" }));
    expect(onReadAgain).toHaveBeenCalledWith(7);
  });

  it("does not offer a reread that would drop other waiting files", () => {
    show({ onReadAgain: vi.fn(), otherFilesWait: true });
    expect(screen.queryByRole("button", { name: "Read this file again" })).toBeNull();
  });
});

describe("InboxPreviewItem foreign currency conversion display", () => {
  it("shows native USD amount, SBI rate date and INR equivalent", () => {
    const item = batchItem("no conflicts");
    item.preview!.diff_events = [
      {
        index: 0,
        status: "new",
        reason: null,
        trade_date: "2024-06-15",
        event_type: "BUY",
        instrument_name: "Apple Inc",
        account_label: "Schwab",
        quantity: "5",
        price: "200.00",
        amount: "1000.00",
        currency: "USD",
        fx_rate: "83.42",
        fx_date: "2024-06-14",
        fx_source: "sbi_tt_buy",
        inr_amount: "83420.00",
        fx_missing_date: null,
        fx_not_fetched: false,
      } as unknown as NonNullable<typeof item.preview>["diff_events"][number],
    ];
    const { container } = render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("$1,000.00");
    expect(text).toContain("₹83,420.00");
    expect(text).toContain("83.42");
  });

  it("shows missing exchange rate date and unfetched hint when rate is unavailable", () => {
    const item = batchItem("no conflicts");
    item.preview!.diff_events = [
      {
        index: 0,
        status: "new",
        reason: null,
        trade_date: "2026-08-10",
        event_type: "BUY",
        instrument_name: "Apple Inc",
        account_label: "Schwab",
        quantity: "5",
        price: "200.00",
        amount: "1000.00",
        currency: "USD",
        fx_rate: null,
        fx_date: null,
        fx_source: null,
        inr_amount: null,
        fx_missing_date: "2026-08-10",
        fx_not_fetched: true,
      } as unknown as NonNullable<typeof item.preview>["diff_events"][number],
    ];
    const { container } = render(
      <InboxPreviewItem
        item={item}
        privacy={false}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );
    const text = container.textContent ?? "";
    expect(text).toContain("$1,000.00");
    expect(text).toContain("Rate not fetched yet");
  });
});

describe("InboxPreviewItem balances kept in rupees", () => {
  function balanceItem(): BatchItem {
    const item = batchItem("Same-day CONTRIBUTION exists (#1: ₹1,00,000.00)");
    const [row] = item.preview!.diff_events;
    item.preview!.diff_events = [
      {
        ...row,
        instrument_kind: "ppf",
        instrument_name: "Demo PPF",
        event_type: "CONTRIBUTION",
        quantity: "150000.0000",
        amount: "150000.00",
      },
    ];
    const holding = { person: "A (******234F)", account: "Demo Bank · PPF-1" };
    item.preview!.reread = {
      import_file_id: 4,
      undo_decisions: [
        {
          import_file_id: 4,
          filename: "year.json",
          instrument: "Demo PPF",
          kind: "kept_both",
          what_was_done: "Kept both Demo PPF rows: a contribution of ₹1,20,000.00.",
          if_wrong: "If they are one payment of ₹1,20,000.00, delete one.",
        },
      ],
      lost_edits: [
        {
          kind: "delete",
          instrument: "Demo PPF",
          account: "Demo Bank · PPF-1",
          message: "You deleted Demo PPF on 2024-04-05 (₹50,000.00).",
        },
      ],
      holding_changes: [
        {
          ...holding,
          name: "Demo PPF",
          instrument_kind: "ppf",
          units_before: "110000",
          units_after: "100000.5",
        },
        {
          ...holding,
          name: "Demo Shares",
          instrument_kind: "equity",
          units_before: "1000000000",
          units_after: "1000000000.00000001",
        },
      ],
      nothing_changes: false,
      unanswered: false,
    } as unknown as NonNullable<typeof item.preview>["reread"];
    return item;
  }

  const show = (privacy: boolean) =>
    render(
      <InboxPreviewItem
        item={balanceItem()}
        privacy={privacy}
        setAnswers={noop}
        setDiffFilter={setDiffFilter}
        diffFilter={{}}
      />
    );

  const cells = (name: string) =>
    Array.from(screen.getByRole("cell", { name }).closest("tr")!.cells, (c) => c.textContent);

  it("shows no units for a balance row, and its holding before and after as money", () => {
    show(false);
    const rows = screen.getAllByRole("row").map((tr) => tr.textContent ?? "");
    const added = rows.find((t) => t.includes("Contribution"))!;
    expect(added).toContain("—");
    expect(added.match(/1,50,000/g)).toHaveLength(1);
    expect(rows.find((t) => t.startsWith("Demo PPFA"))).toContain("₹1,10,000.00₹1,00,000.50");
    expect(cells("Demo Shares A (******234F) · Demo Bank · PPF-1").slice(1)).toEqual([
      "1,00,00,00,000",
      "1,00,00,00,000.00000001",
    ]);
  });

  it("masks every amount of a balance in privacy mode, in each place it is told", () => {
    const { container } = show(true);
    const text = container.textContent ?? "";
    for (const amount of ["1,00,000", "1,50,000", "1,20,000", "50,000", "1,10,000"]) {
      expect(text).not.toContain(amount);
    }
    expect(text).toContain("Same-day CONTRIBUTION exists (#1: ₹••••)");
    expect(text).toContain("a contribution of ₹••••.");
    expect(text).toContain("one payment of ₹••••,");
    expect(text).toContain("on 2024-04-05 (₹••••).");
    // Share units stay readable.
    expect(text).toContain("1,00,00,00,000.00000001");
  });
});
