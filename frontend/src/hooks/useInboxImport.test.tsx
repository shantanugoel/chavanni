// @vitest-environment jsdom
import type React from "react";
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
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
    const { hook, sentPan } = await opened(ASHA);
    expect(hook.result.current.panMap[KEY]).toBe(ASHA);

    await act(async () => hook.result.current.linkAccount(KEY, { id: 7, owner_pan: RAVI }));
    await act(async () => hook.result.current.linkAccount(KEY, { id: 8, owner_pan: RAVI }));
    expect(hook.result.current.accountOverrides).toEqual({ [KEY]: 8 });
    expect(sentPan()).toBe(RAVI);

    await act(async () => hook.result.current.linkAccount(KEY, null));
    expect(hook.result.current.accountOverrides).toEqual({});
    expect(hook.result.current.panMap[KEY]).toBe(ASHA);
    expect(sentPan()).toBe(ASHA);
  });

  it("asks for the PAN again when the file has none, and keeps one picked while linked", async () => {
    const { hook, sentPan } = await opened(null);
    await act(async () => hook.result.current.linkAccount(KEY, { id: 7, owner_pan: RAVI }));
    await act(async () => hook.result.current.linkAccount(KEY, null));
    expect(hook.result.current.panMap[KEY]).toBe("");
    expect(sentPan()).toBeUndefined();

    await act(async () => hook.result.current.linkAccount(KEY, { id: 7, owner_pan: RAVI }));
    act(() => void hook.result.current.choosePan(KEY, ASHA));
    await act(async () => hook.result.current.linkAccount(KEY, null));
    expect(hook.result.current.panMap[KEY]).toBe(ASHA);
  });
});
