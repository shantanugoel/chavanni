import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SettingsExtensionsTab } from "./SettingsExtensionsTab";

const mockFetch = vi.fn();

beforeEach(() => {
  mockFetch.mockReset();
  vi.stubGlobal("fetch", mockFetch);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const SAMPLE_PLUGINS_RESPONSE = {
  plugins_enabled: true,
  plugins: [
    {
      id: "asset_drift",
      name: "Asset drift",
      version: "1.0.0",
      description: "Compares asset mix against targets.",
      author: "Chavanni",
      source: "bundled",
      enabled: false,
      status: "off",
      permissions_summary: [
        "Reads your holdings summary and asset classes.",
        "Runs offline inside a sandbox — no network, no files, no secrets.",
      ],
      views: ["holdings"],
      outputs: ["cards", "alerts"],
      settings_schema: [
        { key: "target_equity_pct", label: "Target equity (%)", type: "decimal", default: "60", min: "0", max: "100" },
      ],
      settings_values: { target_equity_pct: "60" },
      last_run_at: null,
      last_run_status: null,
      last_run_duration_ms: null,
      last_run_fuel: null,
      consecutive_failures: 0,
      paused_at: null,
      pause_reason: null,
      last_error: null,
      last_logs: [],
    },
  ],
};

describe("SettingsExtensionsTab", () => {
  it("loads plugins, opens sample preview modal, and toggles global kill switch", async () => {
    mockFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/extensions/plugins")) {
        return new Response(JSON.stringify(SAMPLE_PLUGINS_RESPONSE), { status: 200 });
      }
      if (url.includes("/settings/recipes")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith("/api/extensions/plugins/asset_drift/preview") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            plugin_id: "asset_drift",
            run_date: new Date(Date.UTC(2026, 5, 15)).toISOString().slice(0, 10),
            permissions_summary: SAMPLE_PLUGINS_RESPONSE.plugins[0].permissions_summary,
            cards: [{ key: "asset_drift", title: "Asset drift", subtitle: "Sample preview" }],
            alerts: [],
            proposals: [],
            logs: [],
            duration_ms: 42,
            fuel_consumed: 1000,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/api/extensions/plugins/global") && init?.method === "POST") {
        return new Response(JSON.stringify({ plugins_enabled: false }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });

    const setStatusMsg = vi.fn();
    render(
      <SettingsExtensionsTab
        summary={null}
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={vi.fn()}
        onOpenMcpTab={vi.fn()}
        setErrMsg={vi.fn()}
        setStatusMsg={setStatusMsg}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Asset drift")).toBeTruthy();
    });
    const pluginDocLink = screen.getByRole("link", { name: /How to build a plugin/i });
    expect(pluginDocLink.getAttribute("href")).toBe(
      "https://github.com/shantanugoel/chavanni/blob/main/docs/extending/wasm-plugins.md"
    );
    expect(pluginDocLink.getAttribute("target")).toBe("_blank");
    expect(pluginDocLink.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.getByText("Bundled")).toBeTruthy();

    // Preview on sample data
    fireEvent.click(screen.getByRole("button", { name: /Preview on sample data/ }));
    await waitFor(() => {
      expect(screen.getByTestId("plugin-preview-output")).toBeTruthy();
    });
    fireEvent.click(screen.getAllByRole("button", { name: "Close" })[0]);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Flip global kill switch off
    fireEvent.click(screen.getByRole("switch", { name: "Enable sandboxed WASM plugins" }));
    await waitFor(() => {
      expect(screen.getByTestId("plugins-global-off-banner")).toBeTruthy();
    });
  });

  it("shows accurate plugin Save settings status when global switch is off vs on", async () => {
    const enabledPlugin = {
      ...SAMPLE_PLUGINS_RESPONSE.plugins[0],
      enabled: true,
      status: "active",
    };

    const makeSettingsResponse = (run: Record<string, unknown> | null) =>
      new Response(JSON.stringify({ plugin: enabledPlugin, run }), { status: 200 });

    let pluginsListEnabled = false;
    let settingsRun: Record<string, unknown> | null = null;

    mockFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/extensions/plugins")) {
        return new Response(
          JSON.stringify({ plugins_enabled: pluginsListEnabled, plugins: [enabledPlugin] }),
          { status: 200 }
        );
      }
      if (url.includes("/settings/recipes")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith("/api/extensions/plugins/asset_drift/settings") && init?.method === "POST") {
        return makeSettingsResponse(settingsRun);
      }
      return new Response("{}", { status: 200 });
    });

    const setStatusMsg = vi.fn();
    const setErrMsg = vi.fn();
    const { unmount } = render(
      <SettingsExtensionsTab
        summary={null}
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={vi.fn()}
        onOpenMcpTab={vi.fn()}
        setErrMsg={setErrMsg}
        setStatusMsg={setStatusMsg}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Asset drift")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /^Settings$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Save settings/i }));
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Saved Asset drift settings. Turn on Plugins to refresh the Overview card."
      );
    });
    unmount();

    // Now test with global switch on and a successful run
    pluginsListEnabled = true;
    settingsRun = { ok: true, skipped: false, duration_ms: 15, cards_count: 1, error: null };
    setStatusMsg.mockClear();
    setErrMsg.mockClear();

    const { unmount: unmount2 } = render(
      <SettingsExtensionsTab
        summary={null}
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={vi.fn()}
        onOpenMcpTab={vi.fn()}
        setErrMsg={setErrMsg}
        setStatusMsg={setStatusMsg}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Asset drift")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /^Settings$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Save settings/i }));
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Saved Asset drift settings and refreshed Overview card."
      );
    });
    unmount2();

    // Now test when the plugin refresh fails
    settingsRun = { ok: false, skipped: false, duration_ms: 15, cards_count: 0, error: "boom" };
    setStatusMsg.mockClear();
    setErrMsg.mockClear();

    render(
      <SettingsExtensionsTab
        summary={null}
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={vi.fn()}
        onOpenMcpTab={vi.fn()}
        setErrMsg={setErrMsg}
        setStatusMsg={setStatusMsg}
      />
    );

    await waitFor(() => {
      expect(screen.getByText("Asset drift")).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /^Settings$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Save settings/i }));
    await waitFor(() => {
      expect(setErrMsg).toHaveBeenCalledWith(
        "Saved Asset drift settings, but refreshing the Overview card failed: boom"
      );
    });
  });

  it("asks before replacing an installed plugin and before removing one", async () => {
    const mine = {
      ...SAMPLE_PLUGINS_RESPONSE.plugins[0],
      id: "mine",
      name: "Mine",
      source: "unverified",
      settings_reset: ["Target equity (%)"],
    };
    const writes: string[] = [];
    mockFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST" || init?.method === "DELETE") writes.push(`${init.method} ${url}`);
      if (url.endsWith("/plugins/upload")) {
        return new Response(JSON.stringify({ detail: "Mine 1.0.0 is already installed." }), { status: 409 });
      }
      if (url.endsWith("/plugins/upload?replace=true")) {
        return new Response(JSON.stringify({ ...mine, version: "1.1.0" }), { status: 200 });
      }
      if (url.endsWith("/api/extensions/plugins")) {
        return new Response(JSON.stringify({ plugins_enabled: true, plugins: [mine] }), { status: 200 });
      }
      return new Response(url.includes("/settings/recipes") ? "[]" : "{}", { status: 200 });
    });
    const setErrMsg = vi.fn();
    render(
      <SettingsExtensionsTab
        summary={null}
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={vi.fn()}
        onOpenMcpTab={vi.fn()}
        setErrMsg={setErrMsg}
        setStatusMsg={vi.fn()}
      />
    );
    const row = await screen.findByTestId("plugin-row-mine");
    expect(within(row).getByText(/Target equity \(%\)/)).toBeTruthy();

    fireEvent.change(screen.getByTestId("plugin-zip-upload"), {
      target: { files: [new File(["zip"], "mine.zip")] },
    });
    const replace = await screen.findByRole("alertdialog");
    expect(within(replace).getByText("Mine 1.0.0 is already installed.")).toBeTruthy();
    expect(writes).toEqual(["POST /api/extensions/plugins/upload"]);
    fireEvent.click(within(replace).getByRole("button", { name: "Replace" }));
    await waitFor(() => expect(writes).toContain("POST /api/extensions/plugins/upload?replace=true"));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());

    fireEvent.click(within(screen.getByTestId("plugin-row-mine")).getByRole("button", { name: "Remove" }));
    const remove = await screen.findByRole("alertdialog");
    expect(writes).toHaveLength(2);
    fireEvent.click(within(remove).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writes).toContain("DELETE /api/extensions/plugins/mine"));
    expect(setErrMsg).not.toHaveBeenCalledWith(expect.any(String));
  });

  it("shows a plugin's proposals and logs, but not the logs in privacy mode", async () => {
    const mine = {
      ...SAMPLE_PLUGINS_RESPONSE.plugins[0],
      enabled: true,
      status: "active",
      last_run_at: new Date(Date.UTC(2026, 5, 15, 20)).toISOString(),
      last_logs: ["Looked at Example Ltd"],
    };
    mockFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      const answer = url.endsWith("/preview")
        ? {
            plugin_id: mine.id,
            run_date: new Date(Date.UTC(2026, 5, 15)).toISOString().slice(0, 10),
            permissions_summary: [],
            cards: [],
            alerts: [],
            proposals: [{ title: "Example Ltd: split 5:1" }],
            logs: ["Checked 6 holdings"],
            duration_ms: 4,
            fuel_consumed: 10,
          }
        : url.endsWith("/run")
        ? { plugin: mine, run: { ok: true, cards_count: 0, alerts_count: 2, proposals_count: 1 } }
        : url.includes("/settings/recipes")
        ? []
        : { plugins_enabled: true, plugins: [mine] };
      return new Response(JSON.stringify(answer), { status: 200 });
    });
    const setStatusMsg = vi.fn();
    const props = {
      summary: null,
      sampleMode: false,
      onUpdatePreferences: vi.fn(),
      onRunJob: vi.fn(),
      onOpenMcpTab: vi.fn(),
      setErrMsg: vi.fn(),
      setStatusMsg,
    };
    const { rerender } = render(<SettingsExtensionsTab {...props} />);
    fireEvent.click(await screen.findByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(setStatusMsg).toHaveBeenCalledWith("Asset drift returned 2 alerts and 1 proposal.")
    );

    fireEvent.click(screen.getByRole("button", { name: /Last run/ }));
    expect(screen.getByText("Looked at Example Ltd")).toBeTruthy();
    expect(screen.getByText(/01:30 IST/)).toBeTruthy();
    rerender(<SettingsExtensionsTab {...props} privacy />);
    expect(screen.queryByText("Looked at Example Ltd")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Preview on sample data/ }));
    const output = await screen.findByTestId("plugin-preview-output");
    expect(within(output).getByText("Example Ltd: split 5:1")).toBeTruthy();
    expect(within(output).getByText("Checked 6 holdings")).toBeTruthy();
  });

  const COVERAGE_ON = {
    total_shares_checked: 42,
    held_equity_count: 42,
    nse_official_count: 39,
    bse_price_only_count: 3,
    uncovered_count: 0,
    checked_through: [2026, 12, 21].join("-"),
    nse_membership_date: [2026, 12, 21].join("-"),
    sync_enabled: true,
    proposer_enabled: true,
    summary_text:
      "Checked 42 shares to 21 Dec. 3 BSE-only shares were checked by price only.",
  };

  it("renders coverage summary, toggles proposer, and runs proposer job", async () => {
    mockFetch.mockImplementation(async (input: RequestInfo | URL) =>
      new Response(
        String(input).includes("/settings/recipes")
          ? "[]"
          : JSON.stringify({ plugins_enabled: false, plugins: [] }),
        { status: 200 }
      )
    );
    const onUpdatePreferences = vi.fn().mockResolvedValue({ preferences: {} });
    const onRunJob = vi.fn().mockResolvedValue({
      job_name: "propose-corporate-actions",
      status: "ok",
      summary: {
        feed_rows_scanned: 12,
        proposals_submitted: 2,
        notices_submitted: 1,
        sync_skipped: false,
        sync_ok: true,
      },
    });
    const onOpenMcpTab = vi.fn();
    const setStatusMsg = vi.fn();

    render(
      <SettingsExtensionsTab
        summary={
          {
            preferences: { builtin_ca_proposer_enabled: "true" },
            corporate_action_coverage: COVERAGE_ON,
          } as never
        }
        sampleMode={false}
        onUpdatePreferences={onUpdatePreferences}
        onRunJob={onRunJob}
        onOpenMcpTab={onOpenMcpTab}
        setErrMsg={vi.fn()}
        setStatusMsg={setStatusMsg}
      />
    );

    expect(screen.getByText(COVERAGE_ON.summary_text)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /run proposer now/i }));
    await waitFor(() => {
      expect(onRunJob).toHaveBeenCalledWith("propose-corporate-actions");
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Scanned 12 corporate-action rows: 2 proposals and 1 notice added to Inbox."
      );
    });

    fireEvent.click(screen.getByRole("switch", { name: /built-in corporate-action proposer/i }));
    await waitFor(() => {
      expect(onUpdatePreferences).toHaveBeenCalledWith({
        builtin_ca_proposer_enabled: "false",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: /connected apps & ai/i }));
    expect(onOpenMcpTab).toHaveBeenCalled();
  });

  it("reports accurate proposer outcome for zero matches, sync off, and sync errors", async () => {
    mockFetch.mockImplementation(async (input: RequestInfo | URL) =>
      new Response(
        String(input).includes("/settings/recipes")
          ? "[]"
          : JSON.stringify({ plugins_enabled: false, plugins: [] }),
        { status: 200 }
      )
    );
    const onRunJob = vi
      .fn()
      .mockResolvedValueOnce({
        job_name: "propose-corporate-actions",
        status: "ok",
        summary: { feed_rows_scanned: 8, proposals_submitted: 0, notices_submitted: 0, sync_skipped: false, sync_ok: true },
      })
      .mockResolvedValueOnce({
        job_name: "propose-corporate-actions",
        status: "ok",
        summary: { feed_rows_scanned: 0, proposals_submitted: 0, notices_submitted: 0, sync_skipped: true, sync_ok: null },
      })
      .mockResolvedValueOnce({
        job_name: "propose-corporate-actions",
        status: "ok",
        summary: {
          feed_rows_scanned: 4,
          proposals_submitted: 1,
          notices_submitted: 0,
          proposals_created: 1,
          notices_created: 0,
          proposals_deduplicated: 0,
          notices_deduplicated: 0,
          sync_skipped: false,
          sync_ok: false,
          sync_error: "BSE download failed: HTTP 403",
        },
      })
      .mockResolvedValueOnce({
        job_name: "propose-corporate-actions",
        status: "ok",
        summary: {
          feed_rows_scanned: 4,
          proposals_submitted: 1,
          notices_submitted: 0,
          proposals_created: 0,
          notices_created: 0,
          proposals_deduplicated: 1,
          notices_deduplicated: 0,
          sync_skipped: false,
          sync_ok: true,
        },
      })
      .mockResolvedValueOnce({
        job_name: "propose-corporate-actions",
        status: "ok",
        summary: {
          feed_rows_scanned: 6,
          proposals_submitted: 3,
          notices_submitted: 0,
          proposals_created: 1,
          notices_created: 0,
          proposals_deduplicated: 2,
          notices_deduplicated: 0,
          sync_skipped: false,
          sync_ok: true,
        },
      });
    const setErrMsg = vi.fn();
    const setStatusMsg = vi.fn();

    render(
      <SettingsExtensionsTab
        summary={
          {
            preferences: { builtin_ca_proposer_enabled: "true" },
            corporate_action_coverage: COVERAGE_ON,
          } as never
        }
        sampleMode={false}
        onUpdatePreferences={vi.fn()}
        onRunJob={onRunJob}
        onOpenMcpTab={vi.fn()}
        setErrMsg={setErrMsg}
        setStatusMsg={setStatusMsg}
      />
    );

    const btn = screen.getByRole("button", { name: /run proposer now/i });
    fireEvent.click(btn);
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Scanned 8 corporate-action rows — no matching corporate actions found for your holdings."
      );
    });
    fireEvent.click(btn);
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Corporate-action data sync is off (0 rows scanned). Turn on Corporate-action data sync in Settings → Sync & Backups to fetch NSE/BSE notices."
      );
    });
    fireEvent.click(btn);
    await waitFor(() => {
      expect(setErrMsg).toHaveBeenCalledWith(
        "Corporate-action sync had an error (BSE download failed: HTTP 403). Scanned 4 corporate-action rows: 1 proposal and 0 notices added to Inbox."
      );
    });
    fireEvent.click(btn);
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Scanned 4 corporate-action rows — no new corporate actions added (1 already in Inbox)."
      );
    });
    fireEvent.click(btn);
    await waitFor(() => {
      expect(setStatusMsg).toHaveBeenCalledWith(
        "Scanned 6 corporate-action rows: 1 proposal and 0 notices added to Inbox (2 already in Inbox)."
      );
    });
  });
});
