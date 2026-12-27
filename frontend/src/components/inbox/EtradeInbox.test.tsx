import React from "react";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { UnknownFileGuidance } from "./UnknownFileGuidance";
import { InboxUploadTab } from "./InboxUploadTab";
import { useInboxImport } from "../../hooks/useInboxImport";
import { ApiError } from "../../lib/api";
import type { ImportPreviewResponse, UnknownFileDetail } from "../../lib/inbox";

function makePreview(overrides: Partial<ImportPreviewResponse> = {}): ImportPreviewResponse {
  return {
    preview_token: "tok-1",
    file_sha256: "sha-1",
    filename: "BenefitHistory.xlsx",
    source_kind: "etrade_benefit_history",
    parser_version: "etrade-v1",
    already_imported: false,
    existing_import_id: null,
    transcribed_by_agent: false,
    new_count: 1,
    duplicate_count: 0,
    conflict_count: 0,
    skipped_before_count: 0,
    settles_count: 0,
    question_count: 0,
    snapshot_count: 0,
    unconfirmed_accounts: [
      {
        account_key: "broker:E*TRADE:STOCK-PLAN",
        institution: "E*TRADE",
        external_id: "STOCK-PLAN",
        kind: "broker",
        detected_pan: null,
        existing_pan: null,
        holding_pattern: "single",
        needs_confirmation: true,
        is_secondary_joint_copy: false,
        confirmed_pan: null,
        linked_account_without_pan: false,
        pan_required: true,
        pan_required_message: "Choose a PAN for E*TRADE · STOCK-PLAN.",
        owner_conflict: false,
        owner_choice_required: false,
      },
    ],
    diff_events: [],
    depository_groups: [],
    settled_depository: [],
    instrument_questions: [],
    foreign_isin_rupee_confirmation_needed: false,
    foreign_isin_instruments: [],
    warnings: [],
    used_saved_mapping: false,
    column_mapping: null,
    recipe: null,
    reread: null,
    ...overrides,
  };
}

describe("E*TRADE Stock Plan Inbox UX (#333)", () => {
  it("UnknownFileGuidance shows guidance_note and hides Match the columns yourself when can_match_columns is false", () => {
    const info: UnknownFileDetail = {
      code: "unknown_file",
      message: "Wrong E*TRADE report",
      file_kind: "excel",
      file_kind_label: "Excel workbook",
      brand: "E*TRADE",
      columns: [],
      can_match_columns: false,
      guidance_note:
        "This is an E*TRADE ByBenefitType summary workbook. Download BenefitHistory.xlsx instead.",
      supported_formats: [
        { name: "E*TRADE Stock Plan", format: "XLSX", download: "At Work → Benefit History" },
      ],
      recommended_downloads: [
        { name: "E*TRADE Stock Plan", format: "XLSX", download: "At Work → Benefit History" },
      ],
    };
    render(<UnknownFileGuidance info={info} onMatchColumns={vi.fn()} />);
    expect(screen.getByText(/ByBenefitType summary workbook/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Match the columns yourself/i })).toBeNull();
  });

  it("commits BenefitHistory before Cash in a mixed batch even if Cash sorts first, auto-re-previews Cash, and surfaces post-commit warnings", async () => {
    const cashFile = new File(["cash"], "01_Cash_Transactions_2025.xlsx");
    const bhFile = new File(["bh"], "02_BenefitHistory.xlsx");

    let bhCommitted = false;
    const commitOrder: string[] = [];

    const onPreview = vi.fn(async (fd: FormData) => {
      const f = fd.get("file") as File;
      if (f.name.includes("Cash")) {
        if (!bhCommitted) {
          return makePreview({
            preview_token: "tok-cash-0",
            filename: f.name,
            source_kind: "etrade_cash_transactions",
            instrument_questions: [
              {
                instrument_key: "ETRADE_CO:ACME CORP",
                ticker: null,
                incoming_name: "ACME CORP",
                incoming_isin: null,
                kind: "equity",
                question_kind: "company_name_needs_holding",
                prompt: "Import BenefitHistory.xlsx first or save as a separate share.",
                candidate_instrument_id: null,
                candidate_name: null,
                candidate_isin: null,
                candidate_exchange: null,
                candidates: [],
                blocking: false,
                row_count: 1,
              },
            ],
          });
        }
        return makePreview({
          preview_token: "tok-cash-1",
          filename: f.name,
          source_kind: "etrade_cash_transactions",
          instrument_questions: [
            {
              instrument_key: "ETRADE_CO:ACME CORP",
              ticker: null,
              incoming_name: "ACME CORP",
              incoming_isin: null,
              kind: "equity",
              question_kind: "company_name_matches_foreign_share",
              prompt: "Choose which USD holding ACME CORP belongs to.",
              candidate_instrument_id: 42,
              candidate_name: "ACME",
              candidate_isin: null,
              candidate_exchange: null,
              candidates: [
                {
                  instrument_id: 42,
                  name: "ACME",
                  ticker: "ACME",
                  isin: null,
                  exchange: null,
                  currency: "USD",
                },
              ],
              blocking: true,
              row_count: 1,
            },
          ],
        });
      }
      return makePreview({
        preview_token: "tok-bh",
        filename: f.name,
        source_kind: "etrade_benefit_history",
      });
    });

    const onCommit = vi.fn(async (token: string) => {
      commitOrder.push(token);
      if (token === "tok-bh") {
        bhCommitted = true;
        return {
          import_file_id: 10,
          already_imported: false,
          inserted_events: 3,
          skipped_duplicates: 0,
          inserted_snapshots: 0,
          warnings: [
            "Skipped E*TRADE Options sheet (1 grant(s), 0 exercise event(s)).",
          ],
        };
      }
      if (token === "tok-cash-0") {
        throw new ApiError(409, "Preview outdated", { code: "preview_outdated" }, {});
      }
      return {
        import_file_id: 11,
        already_imported: false,
        inserted_events: 1,
        skipped_duplicates: 0,
        inserted_snapshots: 0,
        warnings: [],
      };
    });

    const { result } = renderHook(() =>
      useInboxImport({
        pans: [{ pan: "ABCDE1234F", pan_id: "p1", name: "Aarav", label: "Aarav" } as never],
        onPreview,
        onRereadImport: vi.fn(),
        onCommit,
      })
    );

    act(() => {
      result.current.addFiles([cashFile, bhFile]);
    });
    await act(async () => {
      await result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent);
    });
    expect(result.current.batchItems).toHaveLength(2);
    await act(async () =>
      result.current.repreviewWithPanMap(
        result.current.choosePan("broker:E*TRADE:STOCK-PLAN", "ABCDE1234F")
      )
    );
    // Mixed batch is NOT blocked by Cash's non-blocking company_name_needs_holding
    expect(result.current.missingPoints).toEqual([]);

    await act(async () => {
      await result.current.handleCommit();
    });

    // BenefitHistory committed FIRST even though 01_Cash sorted before 02_BenefitHistory!
    expect(commitOrder).toEqual(["tok-bh", "tok-cash-0"]);
    // Post-commit warnings captured
    expect(result.current.commitWarnings).toEqual([
      "Skipped E*TRADE Options sheet (1 grant(s), 0 exercise event(s)).",
    ]);
    // Cash was auto-re-previewed and now waits with ACME offered as candidate
    expect(result.current.batchItems).toHaveLength(1);
    expect(result.current.batchItems[0].preview?.preview_token).toBe("tok-cash-1");
    expect(result.current.batchItems[0].preview?.instrument_questions?.[0].candidates).toHaveLength(1);

    // Verify InboxUploadTab renders the E*TRADE guide card and post-commit warning box
    render(
      <InboxUploadTab
        s={{ ...result.current, guideOpen: true }}
        pans={[]}
        accounts={[]}
        privacy={false}
      />
    );
    expect(screen.getByText(/E\*TRADE Stock Plan \(RSU, ESPP & Dividends\)/i)).toBeTruthy();
    expect(screen.getByText(/Import notices \(1\)/i)).toBeTruthy();
    expect(screen.getByText(/Skipped E\*TRADE Options sheet/i)).toBeTruthy();
    // Clicking the ACME candidate button works
    const acmeBtn = screen.getByRole("button", { name: /Same as ACME/i });
    expect(acmeBtn).toBeTruthy();
    fireEvent.click(acmeBtn);
  });

  it("masks amounts in the notices shown after a commit when privacy mode is on", () => {
    const { result } = renderHook(() =>
      useInboxImport({ pans: [], onPreview: vi.fn(), onRereadImport: vi.fn(), onCommit: vi.fn() })
    );
    render(
      <InboxUploadTab
        s={{
          ...result.current,
          commitResult: "Committed 1 file.",
          commitWarnings: ["Skipped orphan tax withholding for ORPHAN INC ($37.42)."],
        }}
        pans={[]}
        accounts={[]}
        privacy
      />
    );
    expect(screen.getByText("Skipped orphan tax withholding for ORPHAN INC ($••••).")).toBeTruthy();
    expect(screen.queryByText(/37\.42/)).toBeNull();
  });
});
