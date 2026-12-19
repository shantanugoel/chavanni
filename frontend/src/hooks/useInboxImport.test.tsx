// @vitest-environment jsdom
import type React from "react";
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../lib/api";
import type { ImportPreviewResponse } from "../lib/inbox";
import { useInboxImport } from "./useInboxImport";

const KEY = "demat:Manual:ACC-1";
const ASHA = "ABCDE1234F";
const RAVI = "QQQQQ1111Q";
const pans = [
  { pan: RAVI, pan_id: "p1", label: "Ravi", is_primary: true },
  { pan: ASHA, pan_id: "p2", label: "Asha", is_primary: false },
];

function previewOf(detected: string | null): ImportPreviewResponse {
  return {
    preview_token: "t",
    already_imported: false,
    new_count: 1,
    conflict_count: 0,
    question_count: 0,
    warnings: [],
    diff_events: [],
    depository_groups: [],
    unconfirmed_accounts: [
      { account_key: KEY, institution: "Manual", external_id: "ACC-1", detected_pan: detected },
    ],
  } as unknown as ImportPreviewResponse;
}

async function opened(detected: string | null) {
  const onPreview = vi.fn(async (_form: FormData) => previewOf(detected));
  const hook = renderHook(() =>
    useInboxImport({
      onPreview,
      onCommit: vi.fn(),
      onBatchComplete: vi.fn(),
      onRereadImport: vi.fn(),
      pans,
    } as unknown as Parameters<typeof useInboxImport>[0])
  );
  act(() => hook.result.current.addFiles([new File(["x"], "made-up.csv")]));
  await act(async () => 
    hook.result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent)
  );
  const sentPan = () => {
    const form = onPreview.mock.calls[onPreview.mock.calls.length - 1][0];
    return JSON.parse(String(form.get("pan_confirmations") ?? "{}"))[KEY];
  };
  return { hook, sentPan };
}

describe("linking a file to an existing account", () => {
  it("brings back the PAN of the file when the link is taken back", async () => {
    const card = `${KEY}|${ASHA}`;
    const { hook, sentPan } = await opened(ASHA);
    expect(hook.result.current.panMap[card]).toBe(ASHA);

    await act(async () => hook.result.current.linkAccount(card, { id: 7, owner_pan: RAVI }));
    await act(async () => hook.result.current.linkAccount(card, { id: 8, owner_pan: RAVI }));
    expect(hook.result.current.accountOverrides).toEqual({ [card]: 8 });
    expect(sentPan()).toBe(RAVI);

    await act(async () => hook.result.current.linkAccount(card, null));
    expect(hook.result.current.accountOverrides).toEqual({});
    expect(hook.result.current.panMap[card]).toBe(ASHA);
    expect(sentPan()).toBe(ASHA);
  });

  it("asks for the PAN again when the file has none, and keeps one picked while linked", async () => {
    const card = KEY;
    const { hook, sentPan } = await opened(null);
    await act(async () => hook.result.current.linkAccount(card, { id: 7, owner_pan: RAVI }));
    await act(async () => hook.result.current.linkAccount(card, null));
    expect(hook.result.current.panMap[card]).toBe("");
    expect(sentPan()).toBeUndefined();

    await act(async () => hook.result.current.linkAccount(card, { id: 7, owner_pan: RAVI }));
    act(() => void hook.result.current.choosePan(card, ASHA));
    await act(async () => hook.result.current.linkAccount(card, null));
    expect(hook.result.current.panMap[card]).toBe(ASHA);
  });
});

describe("two files with the same account name for two people", () => {
  it("shows two cards and sends each file with its own PAN", async () => {
    const onPreview = vi.fn(async (form: FormData) =>
      previewOf((form.get("file") as File).name === "asha.csv" ? ASHA : RAVI)
    );
    const onCommit = vi.fn(async (..._args: unknown[]) => ({
      inserted_events: 1,
      skipped_duplicates: 0,
      inserted_snapshots: 0,
    }));
    const hook = renderHook(() =>
      useInboxImport({
        onPreview,
        onCommit,
        onBatchComplete: vi.fn(),
        onRereadImport: vi.fn(),
        pans,
      } as unknown as Parameters<typeof useInboxImport>[0])
    );
    act(() =>
      hook.result.current.addFiles([new File(["a"], "asha.csv"), new File(["bb"], "ravi.csv")])
    );
    await act(async () =>
      hook.result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent)
    );
    expect(hook.result.current.mergedAccounts.map((a) => a.detected_pan)).toEqual([ASHA, RAVI]);

    // A link for one person's card isn't used for the other file.
    await act(async () =>
      hook.result.current.linkAccount(`${KEY}|${RAVI}`, { id: 9, owner_pan: RAVI })
    );
    await act(async () => hook.result.current.handleCommit());
    expect(onCommit.mock.calls.map((c) => [c[1], c[5]])).toEqual([
      [{ [KEY]: ASHA }, {}],
      [{ [KEY]: RAVI }, { [KEY]: 9 }],
    ]);
  });
});

describe("a file for an account number that belongs to another person", () => {
  it("fills in nobody and sends only the owner that is picked", async () => {
    const card = `${KEY}|${RAVI}`;
    const onPreview = vi.fn(async (_form: FormData) => {
      const preview = previewOf(RAVI);
      Object.assign(preview.unconfirmed_accounts[0], {
        existing_pan: ASHA,
        owner_conflict: true,
        pan_required: true,
        pan_required_message: "This account belongs to another PAN.",
      });
      return preview;
    });
    const hook = renderHook(() =>
      useInboxImport({
        onPreview,
        onCommit: vi.fn(),
        onBatchComplete: vi.fn(),
        onRereadImport: vi.fn(),
        pans,
      } as unknown as Parameters<typeof useInboxImport>[0])
    );
    act(() => hook.result.current.addFiles([new File(["x"], "ravi.csv")]));
    await act(async () =>
      hook.result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent)
    );
    expect(hook.result.current.panMap[card]).toBe("");
    expect(hook.result.current.missingPoints).toEqual(["This account belongs to another PAN."]);

    await act(async () =>
      hook.result.current.repreviewWithPanMap(hook.result.current.choosePan(card, ASHA))
    );
    const form = onPreview.mock.calls[onPreview.mock.calls.length - 1][0];
    expect(JSON.parse(String(form.get("pan_confirmations")))[KEY]).toBe(ASHA);
    expect(hook.result.current.missingPoints).toEqual([]);
  });

  it("keeps Commit disabled and shows the server's reason next to the account", async () => {
    const card = `${KEY}|${RAVI}`;
    const message =
      "Account Manual · ACC-1 belongs to PAN ••••••234F, but the file names PAN ••••••111Q.";
    let refuse = false;
    const onPreview = vi.fn(async (_form: FormData) => {
      if (refuse) {
        throw new ApiError(
          400,
          message,
          { code: "owner_conflict", account_key: KEY, message },
          {}
        );
      }
      const preview = previewOf(RAVI);
      Object.assign(preview.unconfirmed_accounts[0], {
        existing_pan: ASHA,
        owner_conflict: true,
        pan_required: true,
        pan_required_message: message,
      });
      return preview;
    });
    const hook = renderHook(() =>
      useInboxImport({
        onPreview,
        onCommit: vi.fn(),
        onBatchComplete: vi.fn(),
        onRereadImport: vi.fn(),
        pans,
      } as unknown as Parameters<typeof useInboxImport>[0])
    );
    act(() => hook.result.current.addFiles([new File(["x"], "ravi.csv")]));
    await act(async () =>
      hook.result.current.handlePreview({ preventDefault: () => {} } as React.FormEvent)
    );
    expect(hook.result.current.missingPoints).toEqual([message]);

    refuse = true;
    await act(async () =>
      hook.result.current.repreviewWithPanMap(hook.result.current.choosePan(card, RAVI))
    );
    expect(hook.result.current.accountErrors[card]).toBe(message);
    expect(hook.result.current.missingPoints).toEqual([message]);
    expect(hook.result.current.batchItems[0].error).toBeNull();

    refuse = false;
    const goodPreview = previewOf(RAVI);
    goodPreview.unconfirmed_accounts[0].existing_pan = ASHA;
    goodPreview.unconfirmed_accounts[0].owner_conflict = false;
    goodPreview.unconfirmed_accounts[0].pan_required = false;
    goodPreview.unconfirmed_accounts[0].pan_required_message = null;
    onPreview.mockImplementation(async () => goodPreview);
    await act(async () =>
      hook.result.current.repreviewWithPanMap(hook.result.current.choosePan(card, ASHA))
    );
    expect(hook.result.current.accountErrors[card]).toBeUndefined();
    expect(hook.result.current.missingPoints).toEqual([]);
  });
});
