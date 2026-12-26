import type React from "react";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useInboxImport } from "../../hooks/useInboxImport";
import type { ImportPreviewResponse } from "../../lib/inbox";
import { InboxReviewTab } from "./InboxReviewTab";
import { ManualEventPanel } from "../holdings/ManualEventPanel";

const mockApiJson = vi.fn();
const mockApiBlob = vi.fn();

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    apiJson: (...args: unknown[]) => mockApiJson(...args),
    apiBlob: (...args: unknown[]) => mockApiBlob(...args),
  };
});

function makePreview(overrides: Partial<ImportPreviewResponse> = {}): ImportPreviewResponse {
  return {
    preview_token: "tok-327",
    file_sha256: "sha-327",
    filename: "trades.csv",
    source_kind: "chavanni_csv",
    parser_version: "1",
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
    unconfirmed_accounts: [],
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

describe("Issue #327 inbox import and review queue UI", () => {
  beforeEach(() => {
    mockApiJson.mockReset();
    mockApiBlob.mockReset();
  });

  it("re-previews with instrument_answers when answering a ticker question and resets confirmForeignRupees", async () => {
    const question = {
      instrument_key: "EQUITY:INFY",
      ticker: "INFY",
      incoming_name: "INFY",
      incoming_isin: null,
      kind: "equity",
      question_kind: "ticker_matches_indian_share",
      prompt: "Ticker INFY has no ISIN and matches Infosys Ltd (INE009A01021) on NSE. Is this Infosys Ltd?",
      candidate_instrument_id: 7,
      candidate_name: "Infosys Ltd",
      candidate_isin: "INE009A01021",
      candidate_exchange: "NSE",
      candidates: [],
      blocking: true,
      row_count: 1,
    };
    const previews: FormData[] = [];
    const onPreview = vi.fn(async (fd: FormData) => {
      previews.push(fd);
      const ansRaw = fd.get("instrument_answers");
      return makePreview({
        preview_token: ansRaw ? "tok-repreviewed" : "tok-initial",
        new_count: ansRaw ? 0 : 1,
        conflict_count: ansRaw ? 1 : 0,
        instrument_questions: [question],
        foreign_isin_rupee_confirmation_needed: true,
        foreign_isin_instruments: ["Apple Inc (US0378331005)"],
      });
    });

    const { result } = renderHook(() =>
      useInboxImport({
        pans: [],
        onPreview,
        onRereadImport: vi.fn(),
        onCommit: vi.fn(),
      })
    );

    const file1 = new File(["csv"], "one.csv", { type: "text/csv" });
    act(() => {
      result.current.addFiles([file1]);
    });
    await act(async () => {
      await result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent);
    });
    expect(onPreview).toHaveBeenCalledTimes(1);

    // Tick foreign rupee confirmation, then answer the ticker question -> must re-preview with
    // instrument_answers AND reset confirmForeignRupees so stale confirmation never carries over.
    act(() => {
      result.current.setConfirmForeignRupees(true);
    });
    expect(result.current.confirmForeignRupees).toBe(true);

    const itemId = result.current.batchItems[0].id;
    await act(async () => {
      result.current.setAnswers(itemId, {
        instrumentAnswers: { "EQUITY:INFY": "use_existing:7" },
      });
    });

    await waitFor(() => expect(onPreview).toHaveBeenCalledTimes(2));
    expect(previews[1].get("instrument_answers")).toBe(
      JSON.stringify({ "EQUITY:INFY": "use_existing:7" })
    );
    expect(result.current.confirmForeignRupees).toBe(false);
    expect(result.current.batchItems[0].preview?.conflict_count).toBe(1);
  });

  it("InboxReviewTab renders instrument_questions and foreign-ISIN rupee confirmation and gates Approve", async () => {
    const item = {
      id: 99,
      kind: "statement",
      state: "pending",
      producer: "mcp_token:1",
      producer_label: "test-agent",
      title: "Mixed broker statement",
      summary: "2 rows",
      source_count: 1,
      option_count: 0,
      created_at: new Date(2026, 11, 18).toISOString(),
      updated_at: new Date(2026, 11, 18).toISOString(),
    };
    mockApiJson.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/review-items?state=all")) {
        return { pending_count: 1, items: [item], review_queue_version: "v1" };
      }
      if (url === "/api/review-items/99") {
        return {
          ...item,
          sources: [],
          owner_choices: {},
          preview_revision: "rev-1",
          filename: "mixed.statement-v1.json",
        };
      }
      if (url === "/api/review-items/99/preview") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        const choices = body.owner_choices ?? {};
        return {
          item_id: 99,
          kind: "statement",
          state: "pending",
          preview_revision: choices.confirm_foreign_isin_rupees ? "rev-2" : "rev-1",
          owner_choices: choices,
          statement_preview: {
            file_sha256: "sha-99",
            filename: "mixed.statement-v1.json",
            source_kind: "statement_v1",
            parser_version: "1",
            already_imported: false,
            existing_import_id: null,
            transcribed_by_agent: true,
            out_of_scope_pan: false,
            new_count: 2,
            duplicate_count: 0,
            conflict_count: 0,
            skipped_before_count: 0,
            snapshot_count: 0,
            unconfirmed_accounts: [],
            diff_events: [],
            depository_groups: [],
            settled_depository: [],
            instrument_questions: [
              {
                instrument_key: "EQUITY:INFY",
                ticker: "INFY",
                incoming_name: "INFY",
                incoming_isin: null,
                kind: "equity",
                question_kind: "ticker_matches_indian_share",
                prompt: "Ticker INFY matches Infosys Ltd. Is this Infosys Ltd?",
                candidate_instrument_id: 7,
                candidate_name: "Infosys Ltd",
                candidate_isin: "INE009A01021",
                candidate_exchange: "NSE",
                row_count: 1,
              },
            ],
            foreign_isin_rupee_confirmation_needed: true,
            foreign_isin_instruments: ["Apple Inc (US0378331005)"],
            auto_apply_reasons: [],
            warnings: [],
          },
        };
      }
      throw new Error(`Unexpected url: ${url}`);
    });

    render(<InboxReviewTab pans={[]} privacy={false} />);
    expect(await screen.findByText(/Ticker INFY matches Infosys Ltd/i)).toBeTruthy();

    const approveBtn = screen.getByRole("button", { name: /^Approve/i }) as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(true);

    // Answer ticker question -> still disabled until foreign rupee checkbox is ticked.
    fireEvent.click(screen.getByRole("button", { name: /Use Infosys Ltd/i }));
    await waitFor(() => expect(mockApiJson).toHaveBeenCalledWith(
      "/api/review-items/99/preview",
      expect.objectContaining({ method: "POST" })
    ));
    expect((screen.getByRole("button", { name: /^Approve/i }) as HTMLButtonElement).disabled).toBe(true);

    // Tick rupee confirmation -> Approve becomes enabled.
    fireEvent.click(screen.getByRole("checkbox", { name: /I confirm these amounts are in rupees/i }));
    await waitFor(() =>
      expect((screen.getByRole("button", { name: /^Approve/i }) as HTMLButtonElement).disabled).toBe(false)
    );
  });

  it("ManualEventPanel sends existing_instrument_id when opened from a holding via prefill.instrumentId", async () => {
    const onAddManualEvent = vi.fn(async (_payload: Record<string, unknown>) => ({
      account_label: "US Broker",
    }));
    render(
      <ManualEventPanel
        open={true}
        pans={[{ pan: "ABCDE1234F", pan_id: "pan_1", label: "Primary", is_primary: true }]}
        accounts={[]}
        prefill={{
          kind: "equity",
          name: "Infosys ADR",
          isin: "",
          ticker: "INFY",
          price: "20",
          instrumentId: 42,
        }}
        onClose={vi.fn()}
        onAddManualEvent={onAddManualEvent}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: /Save transaction/i }));
    await waitFor(() => expect(onAddManualEvent).toHaveBeenCalledTimes(1));
    expect(onAddManualEvent.mock.calls[0][0]).toMatchObject({
      existing_instrument_id: 42,
      ticker: "INFY",
      name: "Infosys ADR",
    });
  });
});
