import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "../../api/schema";
import type { BatchItem } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { InboxPreview } from "./InboxPreview";

type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];

function preview(overrides: Partial<ImportPreviewResponse> = {}): ImportPreviewResponse {
  return {
    preview_token: "tok",
    file_sha256: "abc",
    filename: "nopan.csv",
    source_kind: "chavanni_csv",
    parser_version: "v1",
    already_imported: false,
    existing_import_id: null,
    new_count: 1,
    duplicate_count: 0,
    conflict_count: 0,
    skipped_before_count: 0,
    settles_count: 0,
    question_count: 0,
    snapshot_count: 0,
    unconfirmed_accounts: [
      {
        account_key: "demat:Manual:MANUAL",
        institution: "Manual",
        external_id: "MANUAL",
        kind: "demat",
        detected_pan: null,
        existing_pan: null,
        holding_pattern: "single",
        needs_confirmation: true,
        is_secondary_joint_copy: false,
        pan_required: true,
        pan_required_message: "Choose a PAN for Manual · MANUAL.",
      },
    ],
    diff_events: [],
    depository_groups: [],
    settled_depository: [],
    warnings: [],
    ...overrides,
  } as ImportPreviewResponse;
}

function item(prev: ImportPreviewResponse): BatchItem {
  const f = new File(["a"], prev.filename, { type: "text/csv" });
  return {
    id: "file-1",
    file: f,
    fileName: prev.filename,
    preview: prev,
    error: null,
    conflictResolutions: {},
    depositoryAnswers: {},
    commitResult: null,
    commitError: null,
  };
}

function state(batchItems: BatchItem[], panMap: Record<string, string> = {}): InboxImportState {
  const previews = batchItems.map((i) => i.preview).filter(Boolean) as ImportPreviewResponse[];
  return {
    batchItems,
    committableItems: batchItems.filter((i) => i.preview && !i.preview.already_imported),
    missingPoints:
      previews.some((p) =>
        p.unconfirmed_accounts.some(
          (a) => a.pan_required && !panMap[a.account_key]
        )
      )
        ? ["Choose a PAN for Manual · MANUAL."]
        : [],
    panMap,
    accountErrors: {},
    previewFocusTick: 0,
    accountOverrides: {},
    committing: false,
    previewing: false,
    confirmLostEdits: false,
    setConfirmLostEdits: () => {},
    lostEditMessages: [],
    needsLostEditConfirmation: false,
    rereadNothingChanges: false,
    rereadHasChanges: false,
    expandedIds: {},
    diffFilter: {},
    customPanAccounts: {},
    revealedPanInputs: {},
    mergedAccounts: previews.flatMap((p) => p.unconfirmed_accounts),
    totalNew: 1,
    totalDups: 0,
    totalConflicts: 0,
    totalSkippedBefore: 0,
    totalSettles: 0,
    totalQuestions: 0,
    totalSnaps: 0,
    failedPreviewCount: 0,
    totalCommitCount: 1,
    handleCommit: () => {},
    repreviewWithPanMap: () => Promise.resolve(),
    setAccountOverrides: () => {},
    setAnswers: () => {},
    setBatchItems: () => {},
    setDiffFilter: () => {},
    setExpandedIds: () => {},
    setPanMap: () => {},
    setCustomPanAccounts: () => {},
    setRevealedPanInputs: () => {},
    panIdFor: () => "",
  } as unknown as InboxImportState;
}

const pans = [{ pan: "ABCDE1234F", pan_id: "p1", label: "Primary", is_primary: true }];

describe("InboxPreview commit guidance", () => {
  it("disables Commit and lists the missing PAN next to the button", () => {
    const prev = preview();
    render(<InboxPreview s={state([item(prev)])} pans={pans} accounts={[]} privacy={false} />);
    const button = screen.getByRole("button", { name: /Fix 1 missing point first/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("Choose a PAN for Manual · MANUAL.");
  });

  it("enables Commit once the PAN is chosen", () => {
    const prev = preview();
    render(
      <InboxPreview
        s={state([item(prev)], { "demat:Manual:MANUAL": "ABCDE1234F" })}
        pans={pans}
        accounts={[]}
        privacy={false}
      />
    );
    expect(
      (screen.getByRole("button", { name: /Commit 1 transaction/ }) as HTMLButtonElement).disabled
    ).toBe(false);
    expect(screen.queryByText("Before you can commit:")).toBeNull();
  });

  it("lists an unanswered depository question next to Commit", () => {
    const prev = preview({
      unconfirmed_accounts: [],
      conflict_count: 0,
      question_count: 1,
      depository_groups: [
        {
          group_key: "g1",
          pan: "******234F",
          instrument_key: "INE002A01018",
          instrument_name: "Reliance Industries",
          isin: "INE002A01018",
          row_indices: [0],
          add_units: "5.0000",
          skip_units: "0.0000",
          question_kind: "credit",
          needs_answer: true,
          reason: "This file adds 5 units of Reliance Industries that no broker trade explains: add them (cost unknown) or skip them.",
          has_broker_trades: true,
          question_prompt:
            "Choose Add or Skip for the unmatched depository rows of Reliance Industries (******234F): This file adds 5 units of Reliance Industries that no broker trade explains: add them (cost unknown) or skip them.",
        },
      ],
    });
    const batch = item(prev);
    const s = state([batch]);
    s.missingPoints = [prev.depository_groups?.[0]?.question_prompt ?? ""];
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(
      (screen.getByRole("button", { name: /Fix 1 missing point first/ }) as HTMLButtonElement).disabled
    ).toBe(true);
    expect(screen.getByRole("alert").textContent).toContain("Choose Add or Skip");
  });
});


describe("InboxPreview reread", () => {
  function rereadPreview(overrides: Record<string, unknown> = {}) {
    return preview({
      unconfirmed_accounts: [],
      reread: {
        import_file_id: 4,
        undo_decisions: [],
        lost_edits: [],
        holding_changes: [
          {
            person: "Aarav (******234F)",
            account: "Zerodha · ZERODHA-PRIMARY",
            name: "HDFC Bank Ltd",
            units_before: "50",
            units_after: "60",
          },
        ],
        nothing_changes: false,
        unanswered: false,
        starting_pan_confirmations: {},
        starting_account_overrides: {},
        starting_conflict_resolutions: {},
        starting_depository_answers: {},
        ...overrides,
      },
    } as Partial<ImportPreviewResponse>);
  }

  it("shows units before and after for each holding, and uses Commit changes when count is 0", () => {
    const batch = item(rereadPreview());
    const s = state([batch]);
    s.expandedIds = { [batch.id]: true };
    s.totalCommitCount = 0;
    s.rereadHasChanges = true;
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getByText(/Aarav \(\*{6}234F\) · Zerodha/)).toBeTruthy();
    expect(screen.getByText("50")).toBeTruthy();
    expect(screen.getByText("60")).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: "Commit changes" }) as HTMLButtonElement).disabled
    ).toBe(false);
  });

  it("says Nothing changes when holdings do not change", () => {
    const batch = item(
      rereadPreview({ holding_changes: [], nothing_changes: true })
    );
    const s = state([batch]);
    s.expandedIds = { [batch.id]: true };
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getAllByText(/Nothing changes/).length).toBeGreaterThan(0);
  });

  it("asks for the answers first instead of saying that nothing changes", () => {
    const batch = item(
      rereadPreview({ holding_changes: [], nothing_changes: false, unanswered: true })
    );
    const s = state([batch]);
    s.expandedIds = { [batch.id]: true };
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getByText(/Answer the questions below to see how the units change/)).toBeTruthy();
    expect(screen.queryByText(/Nothing changes/)).toBeNull();
  });

  it("lists lost edits and disables Commit until the tick is checked", () => {
    const batch = item(
      rereadPreview({
        lost_edits: [
          {
            kind: "edit",
            instrument: "HDFC Bank Ltd",
            account: "Zerodha · ZERODHA-PRIMARY",
            message: "Your edit to HDFC Bank Ltd would be lost.",
          },
        ],
      })
    );
    const s = state([batch]);
    s.expandedIds = { [batch.id]: true };
    s.lostEditMessages = ["Your edit to HDFC Bank Ltd would be lost."];
    s.needsLostEditConfirmation = true;
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getByText("Your edit to HDFC Bank Ltd would be lost.")).toBeTruthy();
    const button = screen.getByRole("button", { name: /Confirm 1 lost change first/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    const tick = screen.getByLabelText(/Confirm that the listed hand edits/);
    expect(tick).toBeTruthy();
  });
});

describe("InboxPreview account owners", () => {
  it("shows the account the rows will go to and the owner's masked PAN", () => {
    const base = {
      account_key: "demat:Manual:ACC-1@ABCDE1234F",
      institution: "Manual",
      external_id: "HOME-1-111Q",
      kind: "demat",
      detected_pan: "ABCDE1234F",
      existing_pan: null,
      holding_pattern: "single",
      needs_confirmation: false,
      is_secondary_joint_copy: false,
      linked_account_without_pan: false,
      owner_conflict: false,
      owner_choice_required: false,
      pan_required: false,
      pan_required_message: null,
    };
    const asha = preview({
      unconfirmed_accounts: [{ ...base, external_id: "HOME-1", detected_pan: "ABCDE1234F" }],
    });
    const ravi = preview({
      filename: "ravi.csv",
      unconfirmed_accounts: [{ ...base }],
    });
    const a = item(asha);
    a.id = "a";
    const b = item(ravi);
    b.id = "b";
    const s = state([a, b], {
      "demat:Manual:ACC-1@ABCDE1234F|ABCDE1234F": "ABCDE1234F",
      "demat:Manual:ACC-1@ABCDE1234F": "ABCDE1234F",
    });
    render(
      <InboxPreview
        s={s}
        pans={[
          { pan: "ABCDE1234F", pan_id: "p1", label: "Asha", is_primary: true },
          { pan: "QQQQQ1111Q", pan_id: "p2", label: "Ravi", is_primary: false },
        ]}
        accounts={[]}
        privacy={false}
      />
    );
    expect(screen.getByText("Manual · HOME-1-111Q (••••••234F)")).toBeTruthy();
  });

  it("shows each person's masked PAN next to two accounts with the same name", () => {
    const base = {
      account_key: "demat:Manual:ACC-1",
      institution: "Manual",
      external_id: "ACC-1",
      kind: "demat",
      existing_pan: null,
      holding_pattern: "single",
      needs_confirmation: true,
      is_secondary_joint_copy: false,
      linked_account_without_pan: false,
      owner_conflict: false,
      owner_choice_required: false,
      pan_required: true,
      pan_required_message: "Choose a PAN for Manual · ACC-1.",
    };
    const asha = preview({
      unconfirmed_accounts: [{ ...base, detected_pan: "ABCDE1234F" }],
    });
    const ravi = preview({
      filename: "ravi.csv",
      unconfirmed_accounts: [{ ...base, detected_pan: "QQQQQ1111Q" }],
    });
    const a = item(asha);
    a.id = "a";
    const b = item(ravi);
    b.id = "b";
    const s = state([a, b], {
      "demat:Manual:ACC-1|ABCDE1234F": "ABCDE1234F",
      "demat:Manual:ACC-1|QQQQQ1111Q": "QQQQQ1111Q",
    });
    render(
      <InboxPreview
        s={s}
        pans={[
          { pan: "ABCDE1234F", pan_id: "p1", label: "Asha", is_primary: true },
          { pan: "QQQQQ1111Q", pan_id: "p2", label: "Ravi", is_primary: false },
        ]}
        accounts={[]}
        privacy={false}
      />
    );
    expect(screen.getByText("Manual · ACC-1 (••••••234F)")).toBeTruthy();
    expect(screen.getByText("Manual · ACC-1 (••••••111Q)")).toBeTruthy();
    expect(screen.getByText(/File:.*nopan\.csv/)).toBeTruthy();
    expect(screen.getByText(/File:.*ravi\.csv/)).toBeTruthy();
  });

  it("shows a refused owner PAN next to that account rather than as a parse error", () => {
    const base = {
      account_key: "demat:Manual:ACC-1",
      institution: "Manual",
      external_id: "ACC-1",
      kind: "demat",
      existing_pan: null,
      holding_pattern: "single",
      needs_confirmation: true,
      is_secondary_joint_copy: false,
      linked_account_without_pan: false,
      owner_conflict: true,
      owner_choice_required: false,
      pan_required: true,
      pan_required_message: "This account belongs to another PAN.",
    };
    const prev = preview({
      unconfirmed_accounts: [{ ...base, detected_pan: "QQQQQ1111Q" }],
    });
    const batch = item(prev);
    const s = state([batch], { "demat:Manual:ACC-1|QQQQQ1111Q": "QQQQQ1111Q" });
    const message = "Account Manual · ACC-1 belongs to PAN ••••••234F, but the file names PAN ••••••111Q.";
    s.accountErrors = { "demat:Manual:ACC-1|QQQQQ1111Q": message };
    s.missingPoints = [message];
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.queryByText("Parse error")).toBeNull();
    const card = screen.getByText("Manual · ACC-1 (••••••111Q)").closest("div.p-3");
    expect(card).toBeTruthy();
    expect(within(card as HTMLElement).getByText(message)).toBeTruthy();
    const button = screen.getByRole("button", { name: /Fix 1 missing point first/ });
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });
});


describe("InboxPreview while a preview is running", () => {
  it("locks the PAN and account link fields and Commit", () => {
    const prev = preview();
    const batch = item(prev);
    const s = state([batch], { "demat:Manual:MANUAL": "ABCDE1234F" });
    s.previewing = true;
    render(
      <InboxPreview
        s={s}
        pans={pans}
        accounts={[
          {
            id: 7,
            kind: "demat",
            institution: "Manual",
            external_id: "OTHER",
            owner_pan: "ABCDE1234F",
            status: "active",
          },
        ]}
        privacy={false}
      />
    );
    expect(
      (screen.getByLabelText("PAN for Manual MANUAL") as HTMLSelectElement).disabled
    ).toBe(true);
    expect(
      (screen.getByLabelText("Link to existing account") as HTMLSelectElement).disabled
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: /Commit 1 transaction/ }) as HTMLButtonElement).disabled
    ).toBe(true);
  });
});


describe("InboxPreview visible reasons and reset answers", () => {
  it("shows why Commit is off when the preview is out of date", () => {
    const prev = preview({ unconfirmed_accounts: [] });
    const batch = item(prev);
    const s = state([batch]);
    s.previewReady = false;
    s.commitBlockedReason = "The preview is out of date with your choices. Preview again.";
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getByRole("status").textContent).toContain(
      "The preview is out of date with your choices. Preview again."
    );
    expect(
      (screen.getByRole("button", { name: "Nothing to commit yet" }) as HTMLButtonElement).disabled
    ).toBe(true);
  });

  it("shows a visible notice when a saved conflict answer was reset", () => {
    const prev = preview({ unconfirmed_accounts: [] });
    const batch = item(prev);
    batch.answerNotice =
      'Row 6: your "Keep both" answer no longer fits because the row changed. It was reset to Skip.';
    const s = state([batch]);
    s.expandedIds = { [batch.id]: true };
    render(<InboxPreview s={s} pans={pans} accounts={[]} privacy={false} />);
    expect(screen.getByText(/no longer fits because the row changed/)).toBeTruthy();
  });
});
