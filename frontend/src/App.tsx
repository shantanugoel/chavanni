import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { components } from "./api/schema";
import { CommandPalette } from "./components/common/CommandPalette";
import { PageLoadErrorBoundary } from "./components/common/PageLoadError";
import { QualityUiContext } from "./components/common/QualityBadge";
import type { EventEditPayload } from "./lib/eventEdit";
import type { ManualPrefill } from "./components/holdings/ManualEventPanel";
import { duplicateForm } from "./lib/duplicateEvent";
import { manualPanelTitle } from "./lib/manualEntry";
import { holdingFixIn, type HoldingFix } from "./lib/holdingsPanel";
import { AppShell, pageName, type NavBadge, type NavTab } from "./components/shell/AppShell";
import { leavePanel, panelHasTypedText, RightPanel } from "./components/shell/RightPanel";
import { SessionEnded } from "./components/shell/SessionEnded";
import { Button, Callout, Card, Spinner, TooltipProvider } from "./components/ui";
import { hasOpenFocusTrap } from "./hooks/useFocusTrap";
import { useAuthStatus } from "./hooks/useAuthStatus";
import { useHoldingDetail } from "./hooks/useHoldingDetail";
import { useLedgerData } from "./hooks/useLedgerData";
import { useTheme } from "./theme/store";
import type { InboxSubTab } from "./pages/InboxPage";
import {
  DEFAULT_SETTINGS_TAB,
  parseSettingsSubTab,
  type SettingsSubTab,
} from "./lib/settingsTabs";
import { bucketLabel } from "./lib/buckets";
import { panById, panOptionLabel, setKnownPans, splitPanFromHash, splitPanFromSearch } from "./lib/pan";
import { signInCode, signInWithCode } from "./lib/signInLink";
import { buildSameOriginUrl } from "./lib/url";
import { currentFyIst, todayIst } from "./lib/istDate";
import { takesTyping } from "./lib/keyboard";
import { apiJson, setApiDataMode, setSignedOutHandler } from "./lib/api";

// Each page and the holding panels load only when they are first needed, or when the first page is
// ready: a page not opened before then still opens while the server is down. ECharts loads
// separately when a chart actually renders (see charts/echartsLoader.ts).
const pageFiles: Array<() => Promise<unknown>> = [];

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- the same bound as React.lazy
function lazyPage<T extends React.ComponentType<any>>(load: () => Promise<{ default: T }>) {
  pageFiles.push(load);
  return React.lazy(load);
}

async function loadPageFiles() {
  for (const load of pageFiles) await load().catch(() => undefined);
}

const AuthScreen = lazyPage(() =>
  import("./pages/AuthScreen").then((m) => ({ default: m.AuthScreen }))
);
const DataHealthPage = lazyPage(() =>
  import("./pages/DataHealthPage").then((m) => ({ default: m.DataHealthPage }))
);
const HoldingsPage = lazyPage(() =>
  import("./pages/HoldingsPage").then((m) => ({ default: m.HoldingsPage }))
);
const InboxPage = lazyPage(() =>
  import("./pages/InboxPage").then((m) => ({ default: m.InboxPage }))
);
const OverlapRiskPage = lazyPage(() =>
  import("./pages/OverlapRiskPage").then((m) => ({ default: m.OverlapRiskPage }))
);
const OverviewPage = lazyPage(() =>
  import("./pages/OverviewPage").then((m) => ({ default: m.OverviewPage }))
);
const ReconcilePage = lazyPage(() =>
  import("./pages/ReconcilePage").then((m) => ({ default: m.ReconcilePage }))
);
const SettingsPage = lazyPage(() =>
  import("./pages/SettingsPage").then((m) => ({ default: m.SettingsPage }))
);
const TaxPage = lazyPage(() =>
  import("./pages/TaxPage").then((m) => ({ default: m.TaxPage }))
);
const HoldingDetailPanel = lazyPage(() =>
  import("./components/holdings/HoldingDetailPanel").then((m) => ({
    default: m.HoldingDetailPanel,
  }))
);
const ManualEventPanel = lazyPage(() =>
  import("./components/holdings/ManualEventPanel").then((m) => ({
    default: m.ManualEventPanel,
  }))
);

type PreferencesUpdateResponse = components["schemas"]["PreferencesUpdateResponse"];
type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];
type RestoreResponse = components["schemas"]["RestoreResponse"];

type ReverseImportDto = components["schemas"]["ReverseImportDto"];
type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];
type McpTokenCreatedResponse = components["schemas"]["McpTokenCreatedResponse"];
type RecoveryKeyCreatedResponse = components["schemas"]["RecoveryKeyCreatedResponse"];

const TAB_LOADING_LABELS: Record<NavTab, string> = {
  overview: "Loading portfolio & computing returns…",
  holdings: "Loading holdings, lots & transactions…",
  health: "Checking data quality, sources, feeds & backups…",
  tax: "Computing capital gains & income schedules…",
  inbox: "Loading your Inbox…",
  reconcile: "Comparing ledger balances against statements…",
  overlap: "Computing fund overlap & look-through exposure…",
  settings: "Loading settings & access configuration…",
};

function scopeLabel(
  panId: string,
  bucket: string,
  pans: Array<{ pan: string; pan_id: string; label: string }>
): string {
  const pan = panById(pans, panId);
  const panLabel = pan ? panOptionLabel(pan) : panId ? "Selected PAN" : "Family (All PANs)";
  return `${panLabel} · ${bucketLabel(bucket)}`;
}

const PageErrorCard: React.FC<{ message: string; onRetry: () => void }> = ({ message, onRetry }) => (
  <Card role="alert" className="p-6 max-w-xl mx-auto space-y-3 text-center">
    <h2 className="text-lg font-semibold text-ink">
      {message.includes("can't be reached") ? "Chavanni can't be reached" : "This page could not be loaded"}
    </h2>
    <p className="text-base text-ink-muted leading-relaxed">
      {message.includes("can't be reached")
        ? "Check that the server is running, then try again."
        : message}
    </p>
    <Button variant="primary" onClick={onRetry}>
      Try again
    </Button>
  </Card>
);

const LoadingCard: React.FC<{ message: string }> = ({ message }) => (
  <div role="status" aria-live="polite" className="space-y-4 animate-pulse">
    <Card className="p-5 space-y-3">
      <div className="h-3 w-36 rounded-item bg-surface-track" />
      <div className="h-8 w-56 rounded-item bg-surface-track" />
      <div className="h-4 w-full max-w-lg rounded-item bg-surface-track" />
    </Card>
    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
      <Card className="h-24 p-4" />
      <Card className="h-24 p-4" />
      <Card className="h-24 p-4" />
    </div>
    <Card className="p-4 space-y-2">
      <div className="text-center space-y-1 pb-2">
        <div className="text-base font-semibold text-ink">{message}</div>
        <div className="text-sm text-ink-muted">
          Calculating directly from your local ledger.
        </div>
      </div>
      {[0, 1, 2, 3].map((row) => (
        <div key={row} className="grid grid-cols-[1fr_6rem_5rem] items-center gap-3">
          <div className="h-3 rounded-item bg-surface-sunken" />
          <div className="h-3 rounded-item bg-surface-sunken" />
          <div className="h-3 rounded-item bg-surface-sunken" />
        </div>
      ))}
    </Card>
  </div>
);

// Clean the URL once before rendering and save any opaque PAN scope for sign-in. Normalize
// paths such as `//tax` before calling history.replaceState.
const INITIAL_URL_STATE = (() => {
  if (typeof window === "undefined") {
    return { panRef: null as string | null, hash: "", signIn: null };
  }
  const code = signInCode(window.location.hash);
  const fromSearch = splitPanFromSearch(window.location.search);
  const fromHash = splitPanFromHash(code ? "" : window.location.hash);
  const panRef = fromSearch.panRef || fromHash.panRef;
  const cleaned = buildSameOriginUrl(window.location.pathname, fromSearch.search, fromHash.hash);
  const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  if (cleaned !== current) {
    try {
      window.history.replaceState(null, "", cleaned);
    } catch {
      // Never crash on a hostile pathname; the safe URL builder already normalized it.
    }
  }
  // The code works once, so it is used here and not in an effect, which can run twice.
  return { panRef, hash: fromHash.hash, signIn: code ? signInWithCode(code) : null };
})();

const NAV_TABS: readonly NavTab[] = [
  "overview",
  "holdings",
  "health",
  "tax",
  "inbox",
  "reconcile",
  "overlap",
  "settings",
];

function isoDate(value: string | null | undefined): string | null {
  return value && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : null;
}

function settingsPathParts(hash: string): {
  tab: SettingsSubTab | null;
  account: number | null;
  instrument: number | null;
  fxDate: string | null;
} {
  if (typeof window === "undefined") return { tab: null, account: null, instrument: null, fxDate: null };
  const search = new URLSearchParams(window.location.search);
  const hashQuery = hash.includes("?") ? new URLSearchParams(hash.split("?")[1]) : null;
  const tabParam = search.get("tab") ?? hashQuery?.get("tab");
  const account = search.get("account") ?? hashQuery?.get("account");
  const instrument = search.get("instrument") ?? hashQuery?.get("instrument");
  return {
    tab: parseSettingsSubTab(tabParam),
    account: account && /^\d+$/.test(account) ? Number(account) : null,
    instrument: instrument && /^\d+$/.test(instrument) ? Number(instrument) : null,
    fxDate: isoDate(search.get("fx_date") ?? hashQuery?.get("fx_date")),
  };
}

function isLegacyInboxJobsUrl(hash: string, searchText: string, pathname = ""): boolean {
  const hashBase = hash.replace("#", "").split("?")[0];
  const pathBase = pathname.replace(/^\/+/, "").split("/")[0];
  if (hashBase !== "inbox" && (hashBase !== "" || pathBase !== "inbox")) return false;
  const search = new URLSearchParams(searchText);
  const hashQuery = hash.includes("?") ? new URLSearchParams(hash.split("?")[1]) : null;
  const tabParam = search.get("tab") ?? hashQuery?.get("tab");
  const jobParam = search.get("job") ?? hashQuery?.get("job");
  return tabParam === "jobs" || Boolean(jobParam);
}

function initialTab(): NavTab {
  if (
    typeof window !== "undefined" &&
    isLegacyInboxJobsUrl(INITIAL_URL_STATE.hash, window.location.search, window.location.pathname)
  ) {
    return "settings";
  }
  const fromHash = INITIAL_URL_STATE.hash.replace("#", "").split("?")[0] as NavTab;
  if (NAV_TABS.includes(fromHash)) return fromHash;
  const fromPath =
    typeof window !== "undefined"
      ? (window.location.pathname.replace(/^\/+/, "").split("/")[0] as NavTab)
      : null;
  return fromPath && NAV_TABS.includes(fromPath) ? fromPath : "overview";
}

// The Inbox keeps this current while it draws, also when hidden, so the browser's question stops
// as soon as a commit finishes.
const unfinishedImport = { current: false };

/** The build this tab runs, named by page-build.plugin.ts. The dev server doesn't name one. */
const PAGE_BUILD = document.querySelector<HTMLMetaElement>('meta[name="chavanni-build"]')?.content;

/** A reload the app needs, such as after switching to sample data; the browser must not ask. */
function reloadApp() {
  unfinishedImport.current = false;
  window.location.reload();
}

// One tooltip provider for the whole app, so tooltips share one open delay.
export const App: React.FC = () => (
  <TooltipProvider>
    <AppRoot />
  </TooltipProvider>
);

const AppRoot: React.FC = () => {
  const [tab, setTab] = useState<NavTab>(initialTab);
  // Set by the Inbox while files wait in Import; it keeps the page mounted on other tabs.
  const [inboxUnfinished, setInboxUnfinished] = useState(false);
  useEffect(() => {
    if (!inboxUnfinished) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (unfinishedImport.current) e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [inboxUnfinished]);
  // The PAN scope is held as the opaque `pan_id` from /api/meta, never the PAN, so it can go in
  // query strings without reaching access logs or browser history.
  const [selectedPan, setSelectedPan] = useState("");
  // Apply the URL's opaque scope after loading the PAN list.
  const pendingPanRefFromUrl = useRef<string | null>(INITIAL_URL_STATE.panRef);
  const [selectedBucket, setSelectedBucket] = useState("all");
  const [selectedPeriod, setSelectedPeriod] = useState("1Y");
  const [selectedFy, setSelectedFy] = useState("");
  const [selectedInstrumentId, setSelectedInstrumentId] = useState<number | null>(() => {
    if (typeof window === "undefined") return null;
    const m =
      INITIAL_URL_STATE.hash.match(/instrument=(\d+)/) ||
      window.location.search.match(/[?&]instrument=(\d+)/);
    return m ? Number(m[1]) : null;
  });
  const [bonusCreditOpen, setBonusCreditOpen] = useState<{
    instrumentId: number | null;
    date: string;
  } | null>(() => {
    if (typeof window === "undefined") return null;
    const search = new URLSearchParams(window.location.search);
    const hashQuery = window.location.hash.includes("?")
      ? new URLSearchParams(window.location.hash.split("?")[1])
      : null;
    const date = search.get("bonus_credit") || hashQuery?.get("bonus_credit");
    if (!date) return null;
    const instTxt = search.get("instrument") || hashQuery?.get("instrument");
    return {
      instrumentId: instTxt && /^\d+$/.test(instTxt) ? Number(instTxt) : null,
      date,
    };
  });
  const [inboxSubTab, setInboxSubTab] = useState<InboxSubTab>(() => {
    if (typeof window === "undefined") return "upload";
    const search = new URLSearchParams(window.location.search);
    const hashQuery = window.location.hash.includes("?")
      ? new URLSearchParams(window.location.hash.split("?")[1])
      : null;
    const tab = search.get("tab") ?? hashQuery?.get("tab");
    if (tab === "review" || tab === "alerts" || tab === "upload" || tab === "history") return tab;
    return "upload";
  });
  const [inboxSubTabExplicit, setInboxSubTabExplicit] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    const search = new URLSearchParams(window.location.search);
    const hashQuery = window.location.hash.includes("?")
      ? new URLSearchParams(window.location.hash.split("?")[1])
      : null;
    const tab = search.get("tab") ?? hashQuery?.get("tab");
    return tab === "review" || tab === "alerts" || tab === "upload" || tab === "history";
  });
  const [inboxJob, setInboxJob] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    const hashQuery = window.location.hash.includes("?")
      ? new URLSearchParams(window.location.hash.split("?")[1])
      : null;
    return new URLSearchParams(window.location.search).get("job") ?? hashQuery?.get("job") ?? null;
  });
  const [settingsSubTabRequest, setSettingsSubTabRequest] = useState<SettingsSubTab | null>(() => {
    if (
      typeof window !== "undefined" &&
      isLegacyInboxJobsUrl(INITIAL_URL_STATE.hash, window.location.search, window.location.pathname)
    ) {
      return "system";
    }
    return settingsPathParts(typeof window === "undefined" ? "" : window.location.hash).tab;
  });
  const [settingsAccountRequest, setSettingsAccountRequest] = useState<number | null>(
    () => settingsPathParts(typeof window === "undefined" ? "" : window.location.hash).account
  );
  const [settingsInstrumentRequest, setSettingsInstrumentRequest] = useState<number | null>(
    () => settingsPathParts(typeof window === "undefined" ? "" : window.location.hash).instrument
  );
  const [settingsFxDateRequest, setSettingsFxDateRequest] = useState<string | null>(
    () => settingsPathParts(typeof window === "undefined" ? "" : window.location.hash).fxDate
  );
  useEffect(() => {
    // A later visit to Settings must not open at the old date.
    if (tab !== "settings") setSettingsFxDateRequest(null);
  }, [tab]);
  const [manualPanelOpen, setManualPanelOpen] = useState(false);
  const [manualPrefill, setManualPrefill] = useState<ManualPrefill | null>(null);
  const [holdingsNotice, setHoldingsNotice] = useState<string | null>(null);
  const [pendingEditEventId, setPendingEditEventId] = useState<number | null>(null);
  // A form that a fix link opens in the holding panel, once.
  const [pendingFix, setPendingFix] = useState<HoldingFix | null>(() =>
    typeof window === "undefined"
      ? null
      : holdingFixIn(new URLSearchParams(window.location.search)) ??
        holdingFixIn(new URLSearchParams(INITIAL_URL_STATE.hash.split("?")[1] ?? ""))
  );

  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const [privacy, setPrivacy] = useState(false);
  const [bannerError, setBannerErrorState] = useState<string | null>(null);
  const [restoreBanner, setRestoreBanner] = useState<RestoreResponse | null>(null);
  const setBannerError = useCallback((message: string | null) => setBannerErrorState(message), []);
  const { key: themeKey } = useTheme();
  const { auth, setAuth, authError, signInError, loadAuth } = useAuthStatus(
    setBannerError,
    INITIAL_URL_STATE.signIn
  );
  const dataMode = auth?.data_mode === "sample" ? "sample" : "real";
  useEffect(() => {
    setApiDataMode(dataMode);
  }, [dataMode]);

  const {
    meta,
    overview,
    dataHealth,
    holdings,
    holdingsSummary,
    lots,
    events,
    unmatchedSales,
    gains,
    harvest,
    income,
    taxLabels,
    reconcileRows,
    doubleCounts,
    lookThrough,
    imports,
    settingsSummary,
    mcpTokens,
    passkeys,
    sessions,
    recoveryKeyStatus,
    secretNames,
    syncing,
    tabLoading,
    tabError,
    tabDataStaleForChoice,
    loadedScope,
    dataEpoch,
    loadedTabs,
    refreshData,
    refreshAfterWrite,
    noteLedgerVersion,
    notePluginsVersion,
    pluginsRefresh,
    prefetchBucket,
    cancelBucketPrefetch,
    prefetchPanChoices,
    cancelPanPrefetch,
    handleSyncAll,
    hasPan,
    resetData,
  } = useLedgerData({
    auth,
    tab,
    selectedPan,
    selectedBucket,
    selectedPeriod,
    selectedFy,
    setSelectedFy,
    setBannerError,
  });
  // The session can end while the app is open: signed out from another browser, or expired. `auth`
  // stays as it was, so the pages and drafts stay; this is what the sign-in screen works with.
  const [sessionEnded, setSessionEnded] = useState<{
    status: AuthStatusResponse;
    linkError: string | null;
  } | null>(null);
  const sessionEndedRef = useRef(false);
  sessionEndedRef.current = sessionEnded !== null;
  const focusBeforeEndRef = useRef<HTMLElement | null>(null);
  // The sign-in screen shows a new recovery key once; it closes only when the person goes on.
  const recoveryKeyShownRef = useRef(false);
  const checkSession = useCallback(
    async (linkError: string | null = null) => {
      let status: AuthStatusResponse;
      try {
        status = await apiJson<AuthStatusResponse>("/api/auth/status");
      } catch {
        return; // The server is away; the next request asks again.
      }
      if (!status.authenticated || status.scope !== "full") {
        if (!sessionEndedRef.current) {
          const focused = document.activeElement;
          focusBeforeEndRef.current = focused instanceof HTMLElement ? focused : null;
        }
        setPaletteOpen(false);
        setShortcutsOpen(false);
        // A later check must not take away why the link failed.
        setSessionEnded((prev) => ({ status, linkError: linkError ?? prev?.linkError ?? null }));
        return;
      }
      if (!sessionEndedRef.current) return;
      if ((status.data_mode === "sample" ? "sample" : "real") !== dataMode) {
        reloadApp();
        return;
      }
      setSessionEnded(null);
      setAuth(status);
      void refreshData();
    },
    [dataMode, refreshData, setAuth]
  );
  const checkSessionRef = useRef(checkSession);
  checkSessionRef.current = checkSession;
  const signedIn = Boolean(auth?.authenticated && auth.scope === "full");
  // Browser history and screen readers name the page. No names of people or amounts here.
  const pageTitle = signedIn && !sessionEnded ? pageName(tab) : "Sign in";
  useEffect(() => {
    if (auth !== null) document.title = `${pageTitle} · Chavanni`;
  }, [auth, pageTitle]);
  useEffect(() => {
    if (!signedIn) return;
    setSignedOutHandler(() => void checkSessionRef.current());
    return () => setSignedOutHandler(null);
  }, [signedIn]);
  useEffect(() => {
    if (sessionEnded) return;
    focusBeforeEndRef.current?.focus({ preventScroll: true });
    focusBeforeEndRef.current = null;
  }, [sessionEnded]);

  const firstPageReady = signedIn && loadedTabs[tab];
  useEffect(() => {
    if (!firstPageReady) return;
    const timer = window.setTimeout(() => void loadPageFiles(), 1000);
    return () => window.clearTimeout(timer);
  }, [firstPageReady]);

  const noteLedgerVersionRef = useRef(noteLedgerVersion);
  noteLedgerVersionRef.current = noteLedgerVersion;
  const notePluginsVersionRef = useRef(notePluginsVersion);
  notePluginsVersionRef.current = notePluginsVersion;

  const [pageIsOld, setPageIsOld] = useState(false);
  const [polledPendingReviewCount, setPolledPendingReviewCount] = useState<number | null>(null);
  const [polledReviewQueueVersion, setPolledReviewQueueVersion] = useState<string>("");
  const [polledActiveAlertCount, setPolledActiveAlertCount] = useState<number | null>(null);
  const [polledOtherAlertCount, setPolledOtherAlertCount] = useState<number | null>(null);
  const [polledAlertsVersion, setPolledAlertsVersion] = useState<string>("");
  const pendingReviewCount = polledPendingReviewCount ?? meta?.pending_review_count ?? 0;
  const reviewQueueVersion = polledReviewQueueVersion || meta?.review_queue_version || "";
  const activeAlertCount = polledActiveAlertCount ?? meta?.active_alert_count ?? 0;
  const otherAlertCount = polledOtherAlertCount ?? meta?.other_alert_count ?? 0;
  const alertsVersion = polledAlertsVersion || meta?.alerts_version || "";

  useEffect(() => {
    if (meta?.pending_review_count !== undefined) {
      setPolledPendingReviewCount(meta.pending_review_count);
    }
    if (meta?.review_queue_version) {
      setPolledReviewQueueVersion(meta.review_queue_version);
    }
    if (meta?.active_alert_count !== undefined) {
      setPolledActiveAlertCount(meta.active_alert_count);
      setPolledOtherAlertCount(meta.other_alert_count);
    }
    if (meta?.alerts_version) {
      setPolledAlertsVersion(meta.alerts_version);
    }
  }, [
    meta?.pending_review_count,
    meta?.review_queue_version,
    meta?.active_alert_count,
    meta?.other_alert_count,
    meta?.alerts_version,
  ]);

  // Open the Inbox on what is waiting, then stay there: approving the last item must not take its
  // Undo away. With nothing waiting yet, an item that arrives still opens its tab.
  const inboxSubTabPicked = useRef(false);
  useEffect(() => {
    if (tab !== "inbox") inboxSubTabPicked.current = false;
    if (inboxSubTabExplicit || inboxSubTabPicked.current) return;
    const waiting = pendingReviewCount > 0 ? "review" : activeAlertCount > 0 ? "alerts" : null;
    if (!waiting) return;
    setInboxSubTab(waiting);
    inboxSubTabPicked.current = tab === "inbox";
  }, [tab, inboxSubTabExplicit, pendingReviewCount, activeAlertCount]);

  // Another tab, MCP, a scheduled job or a restart can change the data set or ledger. Ask when
  // this tab regains focus and otherwise at most every 30 s; the server refuses a stale write too.
  useEffect(() => {
    if (!auth?.authenticated || auth.scope !== "full") return;
    let stopped = false;
    let checking = false;
    const check = async () => {
      if (checking) return;
      checking = true;
      try {
        const res = await apiJson<{
          data_mode: string;
          ledger_version?: string;
          pending_review_count?: number;
          review_queue_version?: string;
          active_alert_count?: number;
          other_alert_count?: number;
          alerts_version?: string;
          plugins_version?: string;
          page_build?: string | null;
        }>("/api/data-mode");
        // Signed in again from another tab.
        if (!stopped && sessionEndedRef.current && !recoveryKeyShownRef.current) {
          void checkSessionRef.current();
        }
        if (!stopped && res.data_mode !== dataMode) {
          reloadApp();
          return;
        }
        if (!stopped && PAGE_BUILD && res.page_build) {
          setPageIsOld(res.page_build !== PAGE_BUILD);
        }
        if (!stopped && res.ledger_version) {
          noteLedgerVersionRef.current(res.ledger_version);
        }
        if (!stopped && res.plugins_version) {
          notePluginsVersionRef.current(res.plugins_version);
        }
        // Without its version a count was not read, so its 0 means unknown: keep the last one.
        if (!stopped && res.review_queue_version && typeof res.pending_review_count === "number") {
          setPolledPendingReviewCount(res.pending_review_count);
        }
        if (!stopped && res.review_queue_version) {
          setPolledReviewQueueVersion(res.review_queue_version);
        }
        if (!stopped && res.alerts_version && typeof res.active_alert_count === "number") {
          setPolledActiveAlertCount(res.active_alert_count);
          setPolledOtherAlertCount(res.other_alert_count ?? res.active_alert_count);
        }
        if (!stopped && res.alerts_version) {
          setPolledAlertsVersion(res.alerts_version);
        }
      } catch {
        // The next poll or focus event tries again.
      } finally {
        checking = false;
      }
    };
    void check();
    const onFocus = () => void check();
    const onVisibility = () => {
      if (document.visibilityState === "visible") void check();
    };
    const timer = window.setInterval(() => void check(), 30_000);
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [auth?.authenticated, auth?.scope, dataMode, tab]);
  // The lock screen drops the pages, and with them any unfinished import.
  const locked = auth !== null && (!auth.authenticated || auth.scope !== "full");
  useEffect(() => {
    if (locked) setInboxUnfinished(false);
  }, [locked]);
  useEffect(() => {
    setKnownPans((meta?.pans || []).map((p) => p.pan));
  }, [meta]);
  const { holdingDetail, setHoldingDetail } = useHoldingDetail(
    auth,
    selectedInstrumentId,
    selectedPan,
    dataEpoch
  );
  const gChordRef = useRef<number>(0);

  // The page and address this effect last wrote. Choosing another page adds to the browser's
  // history, so Back returns to the page before. An address from somewhere else, such as Back
  // itself or a link, is only corrected.
  const syncedRef = useRef<{ tab: NavTab; url: string } | null>(null);

  // Sync URL hash for deep-linking right panel & screen
  useEffect(() => {
    const base = `#${tab}`;
    // Keep a deep-linked instrument, inbox sub-tab or focused sync job in the hash across reloads.
    const params: string[] = [];
    if (selectedInstrumentId) params.push(`instrument=${selectedInstrumentId}`);
    if (tab === "inbox") {
      params.push(`tab=${inboxSubTab}`);
    }
    if (tab === "settings") {
      if (settingsSubTabRequest) {
        params.push(`tab=${settingsSubTabRequest}`);
      } else if (inboxJob) {
        params.push("tab=system");
      }
      if (inboxJob && (!settingsSubTabRequest || settingsSubTabRequest === "system")) {
        params.push(`job=${encodeURIComponent(inboxJob)}`);
      }
    }
    const nextHash = params.length > 0 ? `${base}?${params.join("&")}` : base;
    // Never carry a stale `pan=`/`pan_id=` query forward; migrate Inbox/Settings query state to the hash.
    const { search } = splitPanFromSearch(window.location.search);
    const cleanSearch = new URLSearchParams(search);
    if (tab === "inbox" || tab === "settings") {
      cleanSearch.delete("tab");
      cleanSearch.delete("job");
    }
    const searchText = cleanSearch.toString() ? `?${cleanSearch.toString()}` : "";
    const nextUrl = buildSameOriginUrl(window.location.pathname, searchText, nextHash);
    const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    const synced = syncedRef.current;
    if (current !== nextUrl) {
      try {
        if (synced && synced.tab !== tab && synced.url === current) {
          window.history.pushState(null, "", nextUrl);
        } else {
          window.history.replaceState(null, "", nextUrl);
        }
      } catch {
        // Keep the current URL rather than crashing the app.
      }
    }
    syncedRef.current = { tab, url: nextUrl };
  }, [tab, selectedInstrumentId, inboxSubTab, inboxJob, settingsSubTabRequest]);

  // Clean pasted fragments and apply any opaque scope they carry.
  const [hashPanTick, setHashPanTick] = useState(0);
  useEffect(() => {
    const onHashChange = () => {
      const code = signInCode(window.location.hash);
      if (code && !sessionEndedRef.current) {
        // A sign-in link opened in this tab changes only the hash, so start again with it.
        window.location.reload();
        return;
      }
      const synced = syncedRef.current;
      if (sessionEndedRef.current) {
        // The pages wait behind the sign-in screen and must not change.
        if (synced) {
          // A sign-in code must not stay in the history; the page that Back left must.
          if (code) window.history.replaceState(null, "", synced.url);
          else window.history.pushState(null, "", synced.url);
        }
        if (code) void signInWithCode(code).then((error) => checkSessionRef.current(error));
        return;
      }
      if (synced && panelHasTypedText()) {
        window.history.pushState(null, "", synced.url);
        leavePanel(() => window.history.back());
        return;
      }
      const { panRef, hash } = splitPanFromHash(window.location.hash);
      const { search } = splitPanFromSearch(window.location.search);
      const nextUrl = buildSameOriginUrl(window.location.pathname, search, hash);
      const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
      if (nextUrl !== current) {
        try {
          window.history.replaceState(null, "", nextUrl);
        } catch {
          // Keep the current URL rather than crashing the app.
        }
      }
      if (panRef) {
        pendingPanRefFromUrl.current = panRef;
      }
      const nextTab = hash.replace("#", "").split("?")[0] as NavTab;
      const inst = nextTab === "settings" ? null : hash.match(/[?&]instrument=(\d+)/);
      setSelectedInstrumentId(inst ? Number(inst[1]) : null);
      setManualPanelOpen(false);
      setManualPrefill(null);
      setPendingEditEventId(null);
      setPendingFix(null);
      setBonusCreditOpen(null);
      const hashQuery = hash.includes("?") ? new URLSearchParams(hash.split("?")[1]) : null;
      if (nextTab === "inbox") {
        const hashJob = hashQuery?.get("job") ?? null;
        const hashTab = hashQuery?.get("tab");
        if (hashJob || hashTab === "jobs") {
          setInboxJob(hashJob);
          setSettingsSubTabRequest("system");
          setTab("settings");
          setHashPanTick((n) => n + 1);
          return;
        }
        setInboxJob(null);
        if (
          hashTab === "review" ||
          hashTab === "alerts" ||
          hashTab === "upload" ||
          hashTab === "history"
        ) {
          setInboxSubTab(hashTab);
          setInboxSubTabExplicit(true);
        }
      }
      if (
        ["overview", "holdings", "health", "tax", "inbox", "reconcile", "overlap", "settings"].includes(nextTab)
      ) {
        setTab(nextTab);
      }
      if (nextTab === "settings") {
        const parts = settingsPathParts(hash);
        setSettingsSubTabRequest(parts.tab);
        setSettingsAccountRequest(parts.account);
        setSettingsInstrumentRequest(parts.instrument);
        setSettingsFxDateRequest(parts.fxDate);
      }
      setHashPanTick((n) => n + 1);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // Resolve the opaque scope after sign-in and clear it if the PAN was removed.
  useEffect(() => {
    if (!meta) return;
    const pending = pendingPanRefFromUrl.current;
    if (pending) {
      pendingPanRefFromUrl.current = null;
      const hit = panById(meta.pans, pending);
      if (hit) {
        setSelectedPan(hit.pan_id);
        return;
      }
    }
    if (selectedPan && !meta.pans.some((p) => p.pan_id === selectedPan)) setSelectedPan("");
  }, [meta, selectedPan, hashPanTick]);

  // Global keyboard shortcuts: Cmd/Ctrl+K, P privacy, ? shortcuts, g+<key> nav chords
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setShortcutsOpen(false);
        setPaletteOpen((v) => !v);
        return;
      }

      if (takesTyping(document.activeElement)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;

      if (e.key === "p" || e.key === "P") {
        setPrivacy((v) => !v);
        return;
      }
      if (e.key === "?") {
        e.preventDefault();
        setPaletteOpen(false);
        setShortcutsOpen((v) => !v);
        return;
      }

      const now = Date.now();
      if (e.key === "g") {
        gChordRef.current = now;
        return;
      }
      if (now - gChordRef.current < 900) {
        const map: Record<string, NavTab> = {
          o: "overview",
          h: "holdings",
          d: "health",
          t: "tax",
          i: "inbox",
          r: "reconcile",
          l: "overlap",
          s: "settings",
        };
        const target = map[e.key.toLowerCase()];
        if (target) {
          e.preventDefault();
          gChordRef.current = 0;
          leavePanel(() => {
            setSettingsSubTabRequest(null);
            setInboxJob(null);
            setTab(target);
            if (target !== "holdings") {
              setSelectedInstrumentId(null);
              setManualPanelOpen(false);
            }
          });
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleEditEvent = useCallback(
    async (eventId: number, payload: EventEditPayload) => {
      await apiJson(`/api/events/${eventId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await refreshData();
    },
    [refreshData]
  );

  const handleSaveResidency = useCallback(
    async (panId: string, fy: string, answer: boolean | null) => {
      await apiJson("/api/tax/residency", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pan_id: panId, fy, resident_ordinarily: answer }),
      });
      await refreshData();
    },
    [refreshData]
  );

  const handleDeleteEvent = useCallback(
    async (eventId: number, confirmShortfall = false) => {
      await apiJson(`/api/events/${eventId}`, {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm_shortfall: confirmShortfall }),
      });
      await refreshData();
    },
    [refreshData]
  );

  const handleBulkDeleteEvents = useCallback(
    async (eventIds: number[], confirmShortfall = false) => {
      await apiJson("/api/events/bulk-delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ event_ids: eventIds, confirm_shortfall: confirmShortfall }),
      });
      await refreshData();
    },
    [refreshData]
  );

  const handleRemoveInstrument = useCallback(
    async (instrumentId: number, ignoreFutureImports: boolean) => {
      await apiJson(`/api/instruments/${instrumentId}/remove`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          // The request body (not the URL) carries the PAN itself.
          pan: panById(meta?.pans || [], selectedPan)?.pan || null,
          ignore_future_imports: ignoreFutureImports,
          clear_snapshots: true,
        }),
      });
      if (selectedInstrumentId === instrumentId) {
        setSelectedInstrumentId(null);
      }
      await refreshData();
    },
    [refreshData, selectedInstrumentId, selectedPan, meta]
  );

  const navigateQualityPath = useCallback((path: string) => {
    const [beforeHash, hashPart = ""] = path.split("#", 2);
    const [pathPart, queryPart = ""] = beforeHash.split("?", 2);
    const clean = pathPart.replace(/^\/+/, "");
    const map: Record<string, NavTab> = {
      overview: "overview",
      holdings: "holdings",
      health: "health",
      tax: "tax",
      inbox: "inbox",
      reconcile: "reconcile",
      overlap: "overlap",
      settings: "settings",
    };
    const target = map[clean];
    if (!target) return;
    const params = new URLSearchParams(queryPart || hashPart);
    const pid = params.get("pan_id");
    if (pid && hasPan(pid)) setSelectedPan(pid);
    const fyParam = target === "tax" ? params.get("fy") : null;
    if (fyParam) setSelectedFy(fyParam);
    const tabParam = params.get("tab");
    if (target === "inbox") {
      const jobParam = params.get("job");
      if (jobParam || tabParam === "jobs") {
        setInboxJob(jobParam);
        setSettingsSubTabRequest("system");
        setTab("settings");
        return;
      }
      if (tabParam === "review" || tabParam === "alerts" || tabParam === "upload" || tabParam === "history") {
        setInboxSubTab(tabParam);
        setInboxSubTabExplicit(true);
      }
      setInboxJob(null);
    } else {
      setInboxJob(null);
    }
    if (target === "settings") {
      setSettingsSubTabRequest(parseSettingsSubTab(tabParam));
      const account = params.get("account");
      setSettingsAccountRequest(account && /^\d+$/.test(account) ? Number(account) : null);
      const fundInstrument = params.get("instrument");
      setSettingsInstrumentRequest(
        fundInstrument && /^\d+$/.test(fundInstrument) ? Number(fundInstrument) : null
      );
      setSettingsFxDateRequest(isoDate(params.get("fx_date")));
    } else {
      setSettingsAccountRequest(null);
      setSettingsInstrumentRequest(null);
    }
    if (target === "holdings" || target === "tax") {
      const inst = params.get("instrument");
      const instId = inst && /^\d+$/.test(inst) ? Number(inst) : null;
      setSelectedInstrumentId(instId);
      const editEvent = params.get("edit_event");
      setPendingEditEventId(
        target === "holdings" && editEvent && /^\d+$/.test(editEvent)
          ? Number(editEvent)
          : null
      );
      setPendingFix(target === "holdings" && instId !== null ? holdingFixIn(params) : null);
      setManualPanelOpen(false);
      const bonusCredit = target === "holdings" ? params.get("bonus_credit") : null;
      setBonusCreditOpen(
        target === "holdings" && instId !== null && bonusCredit
          ? { instrumentId: instId, date: bonusCredit }
          : null
      );
    } else {
      setSelectedInstrumentId(null);
      setPendingEditEventId(null);
      setPendingFix(null);
      setManualPanelOpen(false);
      setBonusCreditOpen(null);
    }
    setTab(target);
  }, [hasPan]);

  const handleSgbDetailsChanged = useCallback(
    async (instrumentId: number, payload: Record<string, string>) => {
      await apiJson(`/api/instruments/${instrumentId}/sgb-details`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await refreshData();
    },
    [refreshData]
  );

  const handleAlertsStatus = useCallback((count: number, otherCount: number, version: string) => {
    setPolledActiveAlertCount(count);
    setPolledOtherAlertCount(otherCount);
    if (version) setPolledAlertsVersion(version);
  }, []);

  const qualityUi = useMemo(
    () => ({ privacy, navigate: (path: string) => leavePanel(() => navigateQualityPath(path)) }),
    [privacy, navigateQualityPath]
  );

  const handleEnterSample = useCallback(async () => {
    try {
      await apiJson("/api/sample-data/enter", { method: "POST" });
      reloadApp();
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : "Could not open sample data");
    }
  }, [setBannerError]);

  const handleLeaveSample = useCallback(async () => {
    try {
      await apiJson("/api/sample-data/leave", { method: "POST" });
      reloadApp();
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : "Could not leave sample data");
    }
  }, [setBannerError]);

  const navBadges = useMemo<Partial<Record<NavTab, NavBadge>>>(() => {
    const out: Partial<Record<NavTab, NavBadge>> = {};
    const staleCount = dataHealth?.freshness_chips?.filter((c) => c.stale).length || 0;
    // An alert about an item in To review isn't counted beside the item.
    const inboxTotal = pendingReviewCount + otherAlertCount;
    if (inboxTotal > 0) {
      const labelParts: string[] = [];
      if (pendingReviewCount > 0) {
        labelParts.push(`${pendingReviewCount} item${pendingReviewCount === 1 ? "" : "s"} to review`);
      }
      if (otherAlertCount > 0) {
        labelParts.push(`${otherAlertCount} active alert${otherAlertCount === 1 ? "" : "s"}`);
      }
      out.inbox = {
        count: inboxTotal,
        tone: otherAlertCount > 0 ? "warning" : "info",
        label: labelParts.join(", "),
      };
    } else if (staleCount > 0) {
      out.inbox = { count: staleCount, tone: "warning" };
    }
    const reconcileMismatches = loadedTabs.reconcile
      ? reconcileRows.filter((r) => r.status === "mismatch").length
      : overview?.risk_notes.some((n) => n.note_key.includes("reconcile"))
      ? 1
      : 0;
    if (reconcileMismatches > 0) {
      out.reconcile = { count: reconcileMismatches, tone: "warning" };
    }
    const healthCount = dataHealth?.summary.attention_count || 0;
    if (healthCount > 0) {
      out.health = { count: healthCount, tone: "warning" };
    }
    return out;
  }, [overview, reconcileRows, loadedTabs.reconcile, dataHealth, pendingReviewCount, otherAlertCount]);

  const closeManualPanel = useCallback(() => {
    setManualPanelOpen(false);
    setManualPrefill(null);
    const back = manualPrefill?.returnTo;
    if (back) {
      setTab(back.tab);
      setSelectedInstrumentId(back.instrumentId);
    }
  }, [manualPrefill]);

  // Escape closes a panel even while its holding detail is still loading (before the panel's
  // focus trap is mounted). When a trap is mounted it handles Escape itself as the topmost trap.
  useEffect(() => {
    if (selectedInstrumentId === null && !manualPanelOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || hasOpenFocusTrap()) return;
      e.preventDefault();
      if (manualPanelOpen) {
        closeManualPanel();
        return;
      }
      setSelectedInstrumentId(null);
      setBonusCreditOpen(null);
      setPendingEditEventId(null);
      setPendingFix(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedInstrumentId, manualPanelOpen, closeManualPanel]);

  // Close a holding detail panel when the person or asset filter changes: it belonged to the
  // old scope and must not stay interactive while the new scope loads. A deep-link that opens a
  // panel together with the new scope (previous panel closed) is kept.
  const prevScopePanelRef = useRef({ scope: `${selectedPan}|${selectedBucket}`, instrument: selectedInstrumentId });
  useEffect(() => {
    const prev = prevScopePanelRef.current;
    const next = { scope: `${selectedPan}|${selectedBucket}`, instrument: selectedInstrumentId };
    prevScopePanelRef.current = next;
    if (prev.scope === next.scope) return;
    if (prev.instrument === null && next.instrument !== null) return;
    setSelectedInstrumentId(null);
    setPendingEditEventId(null);
    setPendingFix(null);
    setBonusCreditOpen(null);
  }, [selectedPan, selectedBucket, selectedInstrumentId]);

  if (auth === null) {
    if (authError) {
      return (
        <main className="min-h-screen flex items-center justify-center bg-surface p-4">
          <Card role="alert" className="p-6 max-w-md w-full space-y-3 text-center">
            <h1 className="text-xl font-semibold text-ink">
              {authError}
            </h1>
            <p className="text-base text-ink-muted leading-relaxed">
              Chavanni could not be reached. Check that the server is running, then try again.
            </p>
            <Button variant="primary" onClick={() => void loadAuth()}>
              Try again
            </Button>
          </Card>
        </main>
      );
    }
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface text-ink-muted text-md">
        Loading Chavanni…
      </div>
    );
  }

  if (!auth.authenticated || auth.scope !== "full") {
    return (
      <PageLoadErrorBoundary resetKey="auth">
        <React.Suspense
          fallback={
            <div className="min-h-screen flex items-center justify-center bg-surface text-ink-muted text-md">
              Loading Chavanni…
            </div>
          }
        >
          <AuthScreen
            hasPasskeys={auth.has_passkeys}
            rpId={auth.rp_id ?? ""}
            webauthnError={auth.webauthn_error ?? null}
            signInError={signInError}
            scope={auth.scope}
            dataMode={dataMode}
            launchMode={auth.launch_mode ?? "web"}
            isDesktopApp={Boolean(auth.is_desktop_app)}
            hasLegacyPasskeys={Boolean(auth.has_legacy_passkeys)}
            onAuthenticated={loadAuth}
          />
        </React.Suspense>
      </PageLoadErrorBoundary>
    );
  }

  const pans = meta?.pans || [];

  const closeRightPanel = () => {
    if (manualPanelOpen) {
      closeManualPanel();
      return;
    }
    setSelectedInstrumentId(null);
    setBonusCreditOpen(null);
    setPendingEditEventId(null);
    setPendingFix(null);
  };
  const rightPanelTitle = manualPanelOpen
    ? manualPanelTitle(!!manualPrefill?.duplicate)
    : holdingDetail?.holding.name || "Holding details";

  const panelContent =
    tab === "holdings" && manualPanelOpen ? (
      <ManualEventPanel
        open={true}
        pans={pans}
        accounts={meta?.accounts || []}
        prefill={manualPrefill}
        privacy={privacy}
        onClose={closeRightPanel}
        onSaved={(message) => setHoldingsNotice(message)}
        onAddManualEvent={async (payload) => {
          const result = await apiJson<{ account_label?: string | null }>(
            "/api/manual-events",
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            }
          );
          await refreshData();
          return result;
        }}
      />
    ) : (tab === "holdings" || tab === "tax") && holdingDetail !== null ? (
      <HoldingDetailPanel
        detail={holdingDetail}
        selectedPan={selectedPan}
        privacy={privacy}
        allotmentLeadDays={meta?.corporate_action_allotment_lead_days ?? 0}
        themeKey={themeKey}
        onClose={closeRightPanel}
        openBonusCreditDate={
          bonusCreditOpen &&
          (bonusCreditOpen.instrumentId === null ||
            bonusCreditOpen.instrumentId === holdingDetail?.holding.instrument_id)
            ? bonusCreditOpen.date
            : null
        }
        onOpenedBonusCredit={() => setBonusCreditOpen(null)}
        onEnterValue={(holding, accountId) =>
          leavePanel(() => {
            const pan = meta?.accounts?.find((account) => account.id === accountId)?.owner_pan;
            setSelectedInstrumentId(null);
            setPendingFix(null);
            setManualPrefill({
              kind: holding.kind,
              name: holding.name,
              isin: holding.isin || "",
              ticker: holding.ticker || "",
              price: "",
              eventType: "VALUATION",
              ...(accountId !== null && pan ? { account: { id: accountId, pan } } : {}),
            });
            setTab("holdings");
            setManualPanelOpen(true);
          })
        }
        onQuickAddTransaction={(holding, fdAccountId) => {
          const fdPan = meta?.accounts?.find((account) => account.id === fdAccountId)?.owner_pan;
          if (fdAccountId !== undefined && !fdPan) return;
          leavePanel(() => {
            setSelectedInstrumentId(null);
            setBonusCreditOpen(null);
            setPendingFix(null);
            const holdingCcy = (holding.currency || "INR").toUpperCase();
            setManualPrefill({
              kind: holding.kind,
              name: holding.name,
              isin: holding.isin || "",
              ticker: holding.ticker || "",
              currency: holdingCcy,
              // HoldingDto.latest_price is in INR; never prefill an INR price into a foreign form.
              price: holdingCcy === "INR" ? (holding.latest_price || "") : "",
              instrumentId: holding.instrument_id,
              ...(fdAccountId !== undefined && fdPan ? {
                fixedDeposit: { instrumentId: holding.instrument_id, accountId: fdAccountId, pan: fdPan },
              } : {}),
            });
            setTab("holdings");
            setManualPanelOpen(true);
          });
        }}
        onDuplicateEvent={(holding, ev) =>
          leavePanel(() => {
            setSelectedInstrumentId(null);
            setBonusCreditOpen(null);
            setPendingFix(null);
            setManualPrefill({
              kind: holding.kind,
              name: holding.name,
              isin: holding.isin || "",
              ticker: holding.ticker || "",
              currency: ev.currency || holding.currency || "INR",
              price: "",
              instrumentId: holding.instrument_id,
              duplicate: duplicateForm(ev, holding, todayIst()),
              takenDates: holdingDetail.events
                .filter((e) => e.account_id === ev.account_id && e.event_type === ev.event_type)
                .map((e) => e.trade_date),
              returnTo: { tab: tab === "tax" ? "tax" : "holdings", instrumentId: holding.instrument_id },
              ...(holding.kind === "fixed_deposit" && ev.account_id && ev.owner_pan ? {
                fixedDeposit: {
                  instrumentId: holding.instrument_id, accountId: ev.account_id, pan: ev.owner_pan,
                },
              } : {}),
            });
            setTab("holdings");
            setManualPanelOpen(true);
          })
        }
        onFixedDepositChanged={async (instrumentId) => {
          setSelectedInstrumentId(instrumentId);
          await refreshData();
        }}
        onCorporateActionsChanged={refreshData}
        onEditEvent={handleEditEvent}
        onDeleteEvent={handleDeleteEvent}
        onRemoveInstrument={handleRemoveInstrument}
        onTaxClassChanged={refreshData}
        onSgbDetailsChanged={handleSgbDetailsChanged}
        editEventId={pendingEditEventId}
        onEditEventHandled={() => setPendingEditEventId(null)}
        // While the linked holding loads, the panel still shows the previous one.
        openFix={
          holdingDetail.holding.instrument_id === selectedInstrumentId ? pendingFix : null
        }
        onFixOpened={() => setPendingFix(null)}
        onFmvChanged={refreshData}
        pans={pans}
        accounts={meta?.accounts || []}
        returnFocusKey={selectedInstrumentId}
      />
    ) : undefined;

  const activeRightPanel = panelContent ? (
    <PageLoadErrorBoundary
      resetKey={`panel-${tab}-${selectedInstrumentId ?? "manual"}`}
      panel={{ title: rightPanelTitle, onClose: closeRightPanel }}
    >
      <React.Suspense
        fallback={
          <RightPanel open title={rightPanelTitle} onClose={closeRightPanel}>
            <Card role="status" className="p-4 text-base text-ink-muted">
              Loading…
            </Card>
          </RightPanel>
        }
      >
        {panelContent}
      </React.Suspense>
    </PageLoadErrorBoundary>
  ) : undefined;

  const loadedScopeParams = new URLSearchParams(loadedScope || "");
  const loadedScopePan = loadedScopeParams.get("pan_id") || "";
  const loadedScopeBucket = loadedScopeParams.get("bucket") || "all";
  const staleScopeName = tabDataStaleForChoice
    ? scopeLabel(loadedScopePan, loadedScopeBucket, pans)
    : "";
  const currentScopeName = scopeLabel(selectedPan, selectedBucket, pans);
  const pagePan = tabDataStaleForChoice ? loadedScopePan : selectedPan;
  const pageBucket = tabDataStaleForChoice ? loadedScopeBucket : selectedBucket;

  const signInAgain = sessionEnded && (
    <PageLoadErrorBoundary resetKey="auth">
      <React.Suspense fallback={null}>
        <AuthScreen
          key={sessionEnded.linkError ?? ""}
          hasPasskeys={sessionEnded.status.has_passkeys}
          rpId={sessionEnded.status.rp_id ?? ""}
          webauthnError={sessionEnded.status.webauthn_error ?? null}
          signInError={sessionEnded.linkError}
          sessionEnded
          scope={sessionEnded.status.scope}
          dataMode={dataMode}
          launchMode={sessionEnded.status.launch_mode ?? "web"}
          isDesktopApp={Boolean(sessionEnded.status.is_desktop_app)}
          hasLegacyPasskeys={Boolean(sessionEnded.status.has_legacy_passkeys)}
          onRecoveryKeyShown={() => {
            recoveryKeyShownRef.current = true;
          }}
          onAuthenticated={() => {
            recoveryKeyShownRef.current = false;
            void checkSession();
          }}
        />
      </React.Suspense>
    </PageLoadErrorBoundary>
  );

  return (
    <QualityUiContext.Provider value={qualityUi}>
    <SessionEnded signIn={signInAgain || null}>
    <AppShell
      activeTab={tab}
      onSelectTab={(t) =>
        leavePanel(() => {
          setSettingsSubTabRequest(null);
          setInboxJob(null);
          setTab(t);
          if (t !== "holdings") {
            setSelectedInstrumentId(null);
            setPendingEditEventId(null);
            setPendingFix(null);
            setManualPanelOpen(false);
            setHoldingsNotice(null);
          }
        })
      }
      pans={pans}
      selectedPan={selectedPan}
      onSelectPan={(pan) => leavePanel(() => setSelectedPan(pan))}
      selectedBucket={selectedBucket}
      onSelectBucket={(bucket) => leavePanel(() => setSelectedBucket(bucket))}
      sampleMode={dataMode === "sample"}
      // Not `reloadApp`: the browser must ask first if an import isn't finished.
      onReloadForUpdate={pageIsOld ? () => leavePanel(() => window.location.reload()) : undefined}
      privacy={privacy}
      onTogglePrivacy={() => setPrivacy((v) => !v)}
      onOpenCommandPalette={() => {
        setShortcutsOpen(false);
        setPaletteOpen(true);
      }}
      onOpenShortcuts={() => {
        setPaletteOpen(false);
        setShortcutsOpen(true);
      }}
      onPrefetchBucket={prefetchBucket}
      onCancelPrefetchBucket={cancelBucketPrefetch}
      onPrefetchPanChoices={prefetchPanChoices}
      onCancelPrefetchPanChoices={cancelPanPrefetch}
      badges={navBadges}
      onLogout={async () => {
        try {
          await fetch("/api/auth/logout", { method: "POST" });
        } finally {
          resetData();
          setSettingsSubTabRequest(null);
          setHoldingDetail(null);
          setBannerError(null);
          await loadAuth();
        }
      }}
      loading={tabLoading}
      dataMode={dataMode}
      onLeaveSample={() => leavePanel(() => void handleLeaveSample())}
      rightPanel={tabDataStaleForChoice ? undefined : activeRightPanel}
    >
      {bannerError && (
        <Callout tone="error" className="mb-4">
          {bannerError}
        </Callout>
      )}

      <PageLoadErrorBoundary resetKey={tab}>
        <React.Suspense fallback={<LoadingCard message={TAB_LOADING_LABELS[tab]} />}>
          {!loadedTabs[tab] ? (
            tabError ? (
              <PageErrorCard message={tabError} onRetry={() => void refreshData()} />
            ) : (
              <LoadingCard message={TAB_LOADING_LABELS[tab]} />
            )
          ) : (
            <>
          {tabDataStaleForChoice && tabError ? (
            <PageErrorCard message={tabError} onRetry={() => void refreshData()} />
          ) : null}
          {tabDataStaleForChoice && !tabError && (
            <div
              role="status"
              aria-live="polite"
              className="mb-4 p-2.5 rounded-box border border-warning/60 bg-warning-soft text-sm text-ink flex items-center gap-2"
            >
              <Spinner className="size-3 text-accent" />
              <span>
                Showing <strong>{staleScopeName}</strong> — loading <strong>{currentScopeName}</strong>…
              </span>
            </div>
          )}
          {restoreBanner && (
            <Callout
              tone="success"
              role="status"
              className="mb-4"
              title={
                <>
                  Restored backup: <span className="font-mono-code">{restoreBanner.source_name}</span>
                </>
              }
              action={
                <Button size="sm" onClick={() => setRestoreBanner(null)}>
                  Dismiss
                </Button>
              }
            >
              {restoreBanner.saved_current_name && (
                <div>
                  Previous state saved as{" "}
                  <span className="font-mono-code text-ink">{restoreBanner.saved_current_name}</span>{" "}
                  under <span className="font-mono-code">backups/pre-restore/</span>.
                </div>
              )}
              <div>
                Connected-app tokens, the alert webhook and uploaded plugins stay paused until you
                resume them in Settings.
              </div>
              {restoreBanner.passkey_warning && (
                <div className="mt-1 flex flex-wrap items-center gap-2 text-warning">
                  <span>{restoreBanner.passkey_warning}</span>
                  <Button
                    variant="link"
                    size="sm"
                    onClick={() => {
                      setSettingsSubTabRequest("security");
                      setTab("settings");
                    }}
                  >
                    Open Security &amp; Secrets
                  </Button>
                </div>
              )}
            </Callout>
          )}
          {tabError && !tabDataStaleForChoice && (
            <Callout
              tone="error"
              className="mb-4"
              title={
                tabError.includes("can't be reached")
                  ? "Chavanni can't be reached"
                  : "Could not refresh this page"
              }
              action={
                <Button size="sm" onClick={() => void refreshData()}>
                  Try again
                </Button>
              }
            >
              {tabError.includes("can't be reached")
                ? "Showing figures from the last successful load; check that the server is running."
                : `${tabError} Showing figures from the last successful load.`}
            </Callout>
          )}
          <div
            hidden={tabDataStaleForChoice && Boolean(tabError)}
            inert={tabDataStaleForChoice && !tabError ? true : undefined}
            aria-busy={tabDataStaleForChoice && !tabError ? true : undefined}
            className={
              tabDataStaleForChoice && !tabError
                ? "opacity-60 pointer-events-none transition-opacity"
                : undefined
            }
          >
          {tab === "overview" && overview && (
            <OverviewPage
              data={overview}
              pluginsRefresh={pluginsRefresh}
              privacy={privacy}
              themeKey={themeKey}
              syncing={syncing}
              selectedPeriod={selectedPeriod}
              onSelectPeriod={setSelectedPeriod}
              sampleMode={dataMode === "sample"}
              launchMode={auth.launch_mode ?? "web"}
              onOpenBackups={() => {
                setSettingsSubTabRequest("system");
                setSettingsAccountRequest(null);
                setSettingsInstrumentRequest(null);
                setSelectedInstrumentId(null);
                setManualPanelOpen(false);
                setTab("settings");
              }}
              onOpenManual={() => {
                setTab("holdings");
                setSelectedInstrumentId(null);
                setManualPrefill(null);
                setHoldingsNotice(null);
                setManualPanelOpen(true);
              }}
              onEnterSample={handleEnterSample}
              onNavigate={(nextTab, extra) => {
                if (extra?.panId) setSelectedPan(extra.panId);
                if (extra?.instrumentId) setSelectedInstrumentId(extra.instrumentId);
                if (extra?.inboxTab) {
                  setInboxSubTab(extra.inboxTab);
                  setInboxSubTabExplicit(true);
                }
                if (extra?.settingsTab) setSettingsSubTabRequest(extra.settingsTab);
                setInboxJob(extra?.inboxJob ?? null);
                setTab(nextTab);
              }}
              onDismissNote={async (noteKey, action) => {
                try {
                  await apiJson(`/api/notes/${encodeURIComponent(noteKey)}/dismiss`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ action, snooze_days: 14 }),
                  });
                  await refreshData();
                } catch (e) {
                  setBannerError(e instanceof Error ? e.message : "Failed to update note");
                }
              }}
              onSyncAll={handleSyncAll}
            />
          )}

          {tab === "health" && dataHealth && (
            <DataHealthPage
              data={dataHealth}
              privacy={privacy}
              accounts={meta?.accounts || []}
              onNavigate={(path) => leavePanel(() => navigateQualityPath(path))}
              onChanged={refreshData}
            />
          )}

          {tab === "holdings" && (
            <HoldingsPage
              holdings={holdings}
              lots={lots}
              events={events}
              unmatchedSales={unmatchedSales}
              selectedPan={pagePan}
              selectedInstrumentId={selectedInstrumentId}
              bucket={pageBucket}
              privacy={privacy}
              sampleMode={dataMode === "sample"}
              onSelectInstrument={(id) =>
                leavePanel(() => {
                  setManualPanelOpen(false);
                  setPendingFix(null);
                  setSelectedInstrumentId(id);
                })
              }
              onOpenManualPanel={() =>
                leavePanel(() => {
                  setSelectedInstrumentId(null);
                  setPendingFix(null);
                  setManualPrefill(null);
                  setHoldingsNotice(null);
                  setManualPanelOpen(true);
                })
              }
              onOpenInbox={() =>
                leavePanel(() => {
                  setSelectedInstrumentId(null);
                  setPendingFix(null);
                  setManualPanelOpen(false);
                  setInboxSubTab("upload");
                  setInboxSubTabExplicit(true);
                  setTab("inbox");
                })
              }
              onEditEvent={handleEditEvent}
              onDeleteEvent={handleDeleteEvent}
              onBulkDeleteEvents={handleBulkDeleteEvents}
              summary={holdingsSummary}
              accounts={meta?.accounts || []}
              onDataChanged={refreshData}
              notice={holdingsNotice}
            />
          )}

          {tab === "tax" && (
            <TaxPage
              pans={pans}
              selectedPan={pagePan}
              onSelectPan={(pan) => leavePanel(() => setSelectedPan(pan))}
              availableFys={
                meta?.available_fys && meta.available_fys.length > 0
                  ? meta.available_fys
                  : [currentFyIst()]
              }
              selectedFy={selectedFy || meta?.current_fy || currentFyIst()}
              onSelectFy={setSelectedFy}
              gains={gains}
              harvest={harvest}
              income={income}
              taxLabels={taxLabels}
              privacy={privacy}
              sampleMode={dataMode === "sample"}
              themeKey={themeKey}
              onEditEvent={handleEditEvent}
              onSaveResidency={handleSaveResidency}
              onPricesSaved={refreshData}
              onOpenTaxClass={(instrumentId) =>
                leavePanel(() => {
                  setManualPanelOpen(false);
                  setPendingFix(null);
                  setSelectedInstrumentId(instrumentId);
                })
              }
              onError={(message) => setBannerError(message)}
            />
          )}

          {tab === "reconcile" && (
            <ReconcilePage
              rows={reconcileRows}
              doubleCounts={doubleCounts}
              privacy={privacy}
              onFixOpeningLot={(row) => {
                setSelectedInstrumentId(row.instrument_id);
                setTab("holdings");
              }}
            />
          )}

          {tab === "overlap" && lookThrough && (
            <OverlapRiskPage
              data={lookThrough}
              privacy={privacy}
              sampleMode={dataMode === "sample"}
              themeKey={themeKey}
              onRunJob={async (jobName) => {
                await apiJson(`/api/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST" });
                await refreshData();
              }}
            />
          )}

          {tab === "settings" && (
            <SettingsPage
              summary={settingsSummary}
              mcpTokens={mcpTokens}
              passkeys={passkeys}
              sessions={sessions}
              recoveryKeyStatus={recoveryKeyStatus}
              secretNames={secretNames}
              pans={pans}
              accounts={meta?.accounts || []}
              privacy={privacy}
              dataMode={dataMode}
              launchMode={auth.launch_mode ?? "web"}
              currentRpId={auth.rp_id ?? null}
              initialSubTab={settingsSubTabRequest ?? (inboxJob ? "system" : DEFAULT_SETTINGS_TAB)}
              onChangeSubTab={(next) => {
                setSettingsSubTabRequest(next);
                setSettingsFxDateRequest(null);
                if (next !== "system") setInboxJob(null);
              }}
              initialAccountId={settingsAccountRequest}
              initialInstrumentId={settingsInstrumentRequest}
              initialFxDate={settingsFxDateRequest}
              onUpdatePreferences={async (prefs, confirmBackupSecondDir = false) => {
                const res = await apiJson<PreferencesUpdateResponse>("/api/settings/preferences", {
                  method: "PATCH",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    preferences: prefs,
                    confirm_backup_second_dir: confirmBackupSecondDir,
                  }),
                });
                await refreshData();
                return res;
              }}
              onCreateMcpToken={async (label, expiresInDays, panIds, preset, autoApplyCas) => {
                const res = await apiJson<McpTokenCreatedResponse>("/api/settings/mcp-tokens", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    label,
                    expires_in_days: expiresInDays,
                    pan_ids: panIds,
                    ...(preset ? { preset } : {}),
                    auto_apply_cas: Boolean(autoApplyCas),
                  }),
                });
                await refreshData();
                return res;
              }}
              onToggleAutoApplyCas={async (id, enabled) => {
                await apiJson(`/api/settings/mcp-tokens/${id}`, {
                  method: "PATCH",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ auto_apply_cas: enabled }),
                });
                await refreshData();
              }}
              onPauseMcpToken={async (id) => {
                await apiJson(`/api/settings/mcp-tokens/${id}/pause`, { method: "POST" });
                await refreshData();
              }}
              onResumeMcpToken={async (id) => {
                await apiJson(`/api/settings/mcp-tokens/${id}/resume`, { method: "POST" });
                await refreshData();
              }}
              onRevokeMcpToken={async (id) => {
                await apiJson(`/api/settings/mcp-tokens/${id}`, { method: "DELETE" });
                await refreshData();
              }}
              onUpsertPan={async (pan, label, isPrimary) => {
                await apiJson("/api/settings/pans", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ pan, label, is_primary: isPrimary }),
                });
                await refreshData();
              }}
              onReassignAccountPan={async (accountId, ownerPan) => {
                await apiJson(`/api/settings/accounts/${accountId}/reassign-pan`, {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ owner_pan: ownerPan }),
                });
                await refreshData();
              }}
              onSetAccountLink={async (accountId, holdsInAccountId, targetKind, instrumentId) => {
                await apiJson(`/api/settings/accounts/${accountId}/link`, {
                  method: "PUT",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    holds_in_account_id: holdsInAccountId,
                    ...(targetKind ? { target_kind: targetKind } : {}),
                    ...(instrumentId != null ? { instrument_id: instrumentId } : {}),
                  }),
                });
                await refreshData();
              }}
              onSignOutSession={async (id) => {
                await apiJson(`/api/settings/sessions/${id}`, { method: "DELETE" });
                await refreshData();
              }}
              onSignOutOtherSessions={async () => {
                const res = await apiJson<{ signed_out: number }>(
                  "/api/settings/sessions/sign-out-others",
                  { method: "POST" }
                );
                await refreshData();
                return res.signed_out;
              }}
              onCreateRecoveryKey={async () => {
                const res = await apiJson<RecoveryKeyCreatedResponse>(
                  "/api/settings/recovery-key",
                  { method: "POST" }
                );
                await refreshData();
                return res;
              }}
              onDeletePasskey={async (id) => {
                const res = await apiJson<{ signed_out: number }>(
                  `/api/settings/passkeys/${id}`,
                  { method: "DELETE" }
                );
                await refreshData();
                return res.signed_out;
              }}
              onSaveSecret={async (name, value) => {
                await apiJson("/api/settings/secrets", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ name, value }),
                });
                await refreshData();
              }}
              onDeleteSecret={async (name) => {
                await apiJson(`/api/settings/secrets/${encodeURIComponent(name)}`, {
                  method: "DELETE",
                });
                await refreshData();
              }}
              onUpdateSchedule={async (jobName, enabled, cron) => {
                await apiJson(`/api/settings/schedules/${encodeURIComponent(jobName)}`, {
                  method: "PUT",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ enabled, cron }),
                });
                await refreshData();
              }}
              onRunJob={async (jobName) => {
                const res = await apiJson<{
                  job_name: string;
                  status: string;
                  summary: Record<string, unknown>;
                }>(`/api/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST" });
                await refreshData();
                return res;
              }}
              onRestoreIgnoredInstrument={async (instrumentId) => {
                await apiJson(`/api/settings/ignored-instruments/${instrumentId}`, {
                  method: "DELETE",
                });
                await refreshData();
              }}
              onRunBackup={async () => {
                await apiJson("/api/jobs/backup/run", { method: "POST" });
                await refreshData();
              }}
              onResetNotes={async () => {
                await apiJson("/api/settings/notes/reset", { method: "POST" });
                await refreshData();
              }}
              onRestored={async (res) => {
                setSelectedPan("");
                setSelectedBucket("all");
                setSelectedInstrumentId(null);
                setManualPanelOpen(false);
                setSettingsSubTabRequest("system");
                setBannerError(null);
                setRestoreBanner(res);
                setInboxUnfinished(false);
                resetData();
                await loadAuth();
                if (!res.reauth_required) {
                  await refreshData();
                }
              }}
              onRefresh={refreshData}
            />
          )}
          </div>
            </>
          )}
          {/* Unfinished import work stays, asleep, while the person looks at another page. */}
          {((tab === "inbox" && loadedTabs.inbox) || inboxUnfinished) && (
            <React.Activity
              mode={tab === "inbox" && loadedTabs.inbox ? "visible" : "hidden"}
            >
            <InboxPage
              unfinishedRef={unfinishedImport}
              onUnfinishedChange={setInboxUnfinished}
              imports={imports}
              pans={pans}
              accounts={meta?.accounts || []}
              staleChips={dataHealth?.freshness_chips?.filter((c) => c.stale) || []}
              activeSubTab={inboxSubTab}
              pendingReviewCount={pendingReviewCount}
              reviewQueueVersion={reviewQueueVersion}
              activeAlertCount={activeAlertCount}
              alertsVersion={alertsVersion}
              onChangeSubTab={(next) => {
                setInboxSubTab(next);
                setInboxSubTabExplicit(true);
                setInboxJob(null);
              }}
              onReviewMutated={async () => {
                await refreshAfterWrite();
              }}
              onQueueStatus={(count, version) => {
                setPolledPendingReviewCount(count);
                if (version) setPolledReviewQueueVersion(version);
              }}
              onAlertsStatus={handleAlertsStatus}
              privacy={privacy}
              sampleMode={dataMode === "sample"}
              onPreview={async (fd) =>
                apiJson<ImportPreviewResponse>("/api/imports/preview", {
                  method: "POST",
                  body: fd,
                })
              }
              onRereadImport={async (id, fd) =>
                apiJson<ImportPreviewResponse>(`/api/imports/${id}/reread`, {
                  method: "POST",
                  body: fd,
                })
              }
              onCommit={async (
                token,
                panConfirmations,
                includeConflicts,
                conflictResolutions,
                depositoryAnswers,
                accountOverrides,
                confirmLostEdits,
                skipRefresh,
                instrumentAnswers,
                confirmForeignIsinRupees
              ) => {
                const res = await apiJson<{
                  already_imported: boolean;
                  inserted_events: number;
                  skipped_duplicates: number;
                  inserted_snapshots: number;
                  settled_events?: number;
                  settled_stored_rows?: number;
                }>("/api/imports/commit", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    preview_token: token,
                    pan_confirmations: panConfirmations,
                    include_conflicts: includeConflicts,
                    conflict_resolutions: conflictResolutions,
                    depository_answers: depositoryAnswers,
                    account_overrides: accountOverrides,
                    confirm_lost_edits: confirmLostEdits ?? false,
                    instrument_answers: instrumentAnswers ?? {},
                    confirm_foreign_isin_rupees: confirmForeignIsinRupees ?? false,
                  }),
                });
                if (!skipRefresh) {
                  await refreshAfterWrite();
                }
                return res;
              }}
              onBatchComplete={async () => {
                await refreshAfterWrite();
              }}
              onEditsLostByReverse={(id) =>
                apiJson<components["schemas"]["LostEditDto"][]>(`/api/imports/${id}/lost-edits`)
              }
              onReverseImport={async (id) => {
                const res = await apiJson<ReverseImportDto>(`/api/imports/${id}/reverse`, {
                  method: "POST",
                });
                await refreshAfterWrite();
                return res;
              }}
              onRunJob={async (jobName) => {
                await apiJson(`/api/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST" });
                await refreshAfterWrite();
                setInboxJob(null);
              }}
            />
            </React.Activity>
          )}
        </React.Suspense>
      </PageLoadErrorBoundary>
    </AppShell>
    </SessionEnded>
    <CommandPalette
      open={paletteOpen}
      onClose={() => setPaletteOpen(false)}
      shortcutsOpen={shortcutsOpen}
      onCloseShortcuts={() => setShortcutsOpen(false)}
      pans={pans}
      selectedPan={selectedPan}
      privacy={privacy}
      holdings={holdings}
      onNavigate={(path) => leavePanel(() => navigateQualityPath(path))}
      onSelectPan={(pan) => leavePanel(() => setSelectedPan(pan))}
      onOpenManual={() =>
        leavePanel(() => {
          setTab("holdings");
          setSelectedInstrumentId(null);
          setManualPrefill(null);
          setHoldingsNotice(null);
          setManualPanelOpen(true);
        })
      }
      onSyncAll={handleSyncAll}
      onTogglePrivacy={() => setPrivacy((v) => !v)}
      sampleMode={dataMode === "sample"}
    />
    </QualityUiContext.Provider>
  );
};
