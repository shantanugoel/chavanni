import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "../api/schema";
import { SettingsPage, type SettingsPageProps } from "./SettingsPage";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];

afterEach(() => vi.unstubAllGlobals());

function makeSummary(overrides: Partial<SettingsSummaryResponse> = {}): SettingsSummaryResponse {
  return {
    db_path: "/data/chavanni.db",
    schema_version: 2,
    db_size_bytes: 24576,
    journal_mode: "wal",
    mcp_http_enabled: false,
    mcp_http_url: "http://127.0.0.1:8765/mcp",
    mcp_stdio_command: "uv run chavanni mcp",
    mcp_stdio_argv: ["uv", "run", "chavanni", "mcp"],
    preferences: {},
    dismissed_notes_count: 0,
    backups: [],
    scheduled_jobs: [],
    ignored_instruments: [],
    imports_path: "/data/imports",
    raw_statements_count: 0,
    raw_statements_size_bytes: 0,
    resolved_inbox_files_count: 0,
    second_backup: null,
    ...overrides,
  };
}

function makeProps(overrides: Partial<SettingsPageProps> = {}): SettingsPageProps {
  return {
    summary: makeSummary(),
    mcpTokens: [],
    passkeys: [],
    sessions: [],
    recoveryKeyStatus: null,
    secretNames: [],
    pans: [],
    accounts: [],
    privacy: false,
    onUpdatePreferences: vi.fn(async () => ({ preferences: {}, warnings: [] })),
    onCreateMcpToken: vi.fn(),
    onRevokeMcpToken: vi.fn(async () => {}),
    onUpsertPan: vi.fn(async () => {}),
    onReassignAccountPan: vi.fn(async () => {}),
    onSetAccountLink: vi.fn(async () => {}),
    onDeletePasskey: vi.fn(async () => 0),
    onSignOutSession: vi.fn(async () => {}),
    onSignOutOtherSessions: vi.fn(async () => 0),
    onCreateRecoveryKey: vi.fn(),
    onSaveSecret: vi.fn(async () => {}),
    onDeleteSecret: vi.fn(async () => {}),
    onUpdateSchedule: vi.fn(async () => {}),
    onRunJob: vi.fn(async () => undefined),
    onRestoreIgnoredInstrument: vi.fn(async () => {}),
    onRunBackup: vi.fn(async () => {}),
    onResetNotes: vi.fn(async () => {}),
    onRefresh: vi.fn(async () => {}),
    ...overrides,
  };
}

describe("SettingsPage General tab", () => {
  it("opens General by default with Theme and disabled Restore margin notes when count is 0", () => {
    render(<SettingsPage {...makeProps()} />);

    expect(screen.getByRole("tab", { name: "General" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("heading", { name: "Theme" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Margin notes" })).toBeTruthy();
    const btn = screen.getByRole("button", { name: "Restore margin notes (0)" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
  });

  it("shows — and disables Restore margin notes while summary is loading", () => {
    render(<SettingsPage {...makeProps({ summary: null })} />);

    const btn = screen.getByRole("button", { name: "Restore margin notes (—)" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
  });

  it("restores dismissed margin notes and clears the status when switching tabs", async () => {
    const user = userEvent.setup();
    const onResetNotes = vi.fn(async () => {});
    render(
      <SettingsPage
        {...makeProps({
          summary: makeSummary({ dismissed_notes_count: 3 }),
          onResetNotes,
        })}
      />
    );

    const btn = screen.getByRole("button", { name: "Restore margin notes (3)" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    await user.click(btn);
    expect(onResetNotes).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("button", { name: "Dismiss message" })).toBeTruthy();

    await user.click(screen.getByRole("tab", { name: "Family & PANs" }));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Dismiss message" })).toBeNull();
    });
  });

  it("returns to General when rerendered from mcp to no explicit tab", () => {
    const onChangeSubTab = vi.fn();
    const props = makeProps({ initialSubTab: "mcp", onChangeSubTab });
    const { rerender } = render(<SettingsPage {...props} />);

    expect(
      screen.getByRole("tab", { name: "Connected apps & AI" }).getAttribute("aria-selected")
    ).toBe("true");

    rerender(<SettingsPage {...props} initialSubTab={undefined} />);

    expect(screen.getByRole("tab", { name: "General" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByRole("heading", { name: "Theme" })).toBeTruthy();
  });

  it("no longer renders Theme or Restore margin notes in Sync & Backups", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } }))
    );
    render(<SettingsPage {...makeProps({ initialSubTab: "system" })} />);

    expect(screen.getByRole("tab", { name: "Sync & Backups" }).getAttribute("aria-selected")).toBe(
      "true"
    );
    expect(screen.queryByRole("heading", { name: "Theme" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Restore margin notes/ })).toBeNull();
  });
});
