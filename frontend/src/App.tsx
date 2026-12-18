import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { components } from "./api/schema";
import { CommandPalette } from "./components/common/CommandPalette";
import { QualityUiContext } from "./components/common/QualityBadge";
import {
  HoldingDetailPanel,
  ManualEventPanel,
  type EventEditPayload,
  type ManualPrefill,
} from "./components/holdings/HoldingsPanels";
import { AppShell, type NavBadge, type NavTab, type ThemeMode } from "./components/shell/AppShell";
import { AuthScreen } from "./pages/AuthScreen";
import { DataHealthPage } from "./pages/DataHealthPage";
import { HoldingsPage } from "./pages/HoldingsPage";
import { InboxPage, type InboxSubTab } from "./pages/InboxPage";
import { OverlapRiskPage } from "./pages/OverlapRiskPage";
import { OverviewPage } from "./pages/OverviewPage";
import { ReconcilePage } from "./pages/ReconcilePage";
import { SettingsPage } from "./pages/SettingsPage";
import { TaxPage } from "./pages/TaxPage";
import { panById, splitPanFromHash, splitPanFromSearch } from "./lib/pan";
import { buildSameOriginUrl } from "./lib/url";
import { currentFyIst } from "./lib/istDate";
import { createLatestOnly, type LatestOnly } from "./lib/dataHealth";
import { apiJson } from "./lib/api";

type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];
type MetaResponse = components["schemas"]["MetaResponse"];
type ReverseImportDto = components["schemas"]["ReverseImportDto"];
type OverviewResponse = components["schemas"]["OverviewResponse"];
type HoldingDto = components["schemas"]["HoldingDto"];
type HoldingsSummaryResponse = components["schemas"]["HoldingsSummaryResponse"];
type LotDto = components["schemas"]["LotDto"];
type RecentEventDto = components["schemas"]["RecentEventDto"];
type UnmatchedSaleDto = components["schemas"]["UnmatchedSaleDto"];
type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];
type GainsResponse = components["schemas"]["GainsResponse"];
type TaxHarvestResponse = components["schemas"]["TaxHarvestResponse"];
type ReconcileRowDto = components["schemas"]["ReconcileRowDto"];
type PossibleDoubleCountDto = components["schemas"]["PossibleDoubleCountDto"];
type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type ImportFileDto = components["schemas"]["ImportFileDto"];
type JobRunDto = components["schemas"]["JobRunDto"];
type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];
type IncomeResponse = components["schemas"]["IncomeResponse"];
type TaxLabelsResponse = components["schemas"]["TaxLabelsResponse"];
type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type McpTokenDto = components["schemas"]["McpTokenDto"];
type McpTokenCreatedResponse = components["schemas"]["McpTokenCreatedResponse"];
type PasskeyDto = components["schemas"]["PasskeyDto"];
type SessionDto = components["schemas"]["SessionDto"];
type RecoveryKeyStatusDto = components["schemas"]["RecoveryKeyStatusDto"];
type RecoveryKeyCreatedResponse = components["schemas"]["RecoveryKeyCreatedResponse"];
type DataHealthResponse = components["schemas"]["DataHealthResponse"];
type PreferencesUpdateResponse = components["schemas"]["PreferencesUpdateResponse"];


const TAB_LOADING_LABELS: Record<NavTab, string> = {
  overview: "Loading portfolio & computing returns…",
  holdings: "Loading holdings, lots & transactions…",
  health: "Checking data quality, sources, feeds & backups…",
  tax: "Computing capital gains & income schedules…",
  inbox: "Loading statement imports & sync jobs…",
  reconcile: "Comparing ledger balances against statements…",
  overlap: "Computing fund overlap & look-through exposure…",
  settings: "Loading settings & access configuration…",
};

const LoadingCard: React.FC<{ message: string }> = ({ message }) => (
  <div role="status" aria-live="polite" className="space-y-4 animate-pulse">
    <div className="cv-card p-5 space-y-3">
      <div className="h-3 w-36 rounded bg-[var(--cv-surface-sunken)]" />
      <div className="h-8 w-56 rounded bg-[var(--cv-surface-sunken)]" />
      <div className="h-4 w-full max-w-lg rounded bg-[var(--cv-surface-sunken)]" />
    </div>
    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
      <div className="cv-card h-24 p-4" />
      <div className="cv-card h-24 p-4" />
      <div className="cv-card h-24 p-4" />
    </div>
    <div className="cv-card p-6 text-center space-y-1">
      <div className="text-[13px] font-semibold text-[var(--cv-ink)]">{message}</div>
      <div className="text-[12px] text-[var(--cv-ink-muted)]">
        Calculating directly from your local SQLite ledger.
      </div>
    </div>
  </div>
);

// Clean the URL once before rendering and save any opaque PAN scope for sign-in. Normalize
// paths such as `//tax` before calling history.replaceState.
const INITIAL_URL_STATE = (() => {
  if (typeof window === "undefined") {
    return { panRef: null as string | null, hash: "" };
  }
  const fromSearch = splitPanFromSearch(window.location.search);
  const fromHash = splitPanFromHash(window.location.hash);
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
  return { panRef, hash: fromHash.hash };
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

function initialTab(): NavTab {
  const fromHash = INITIAL_URL_STATE.hash.replace("#", "").split("?")[0] as NavTab;
  if (NAV_TABS.includes(fromHash)) return fromHash;
  const fromPath =
    typeof window !== "undefined"
      ? (window.location.pathname.replace(/^\/+/, "").split("/")[0] as NavTab)
      : null;
  return fromPath && NAV_TABS.includes(fromPath) ? fromPath : "overview";
}

export const App: React.FC = () => {
  const [auth, setAuth] = useState<AuthStatusResponse | null>(null);
  const [tab, setTab] = useState<NavTab>(initialTab);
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
  const [inboxSubTab, setInboxSubTab] = useState<InboxSubTab>("upload");
  const [settingsSubTabRequest, setSettingsSubTabRequest] = useState<
    "family" | "system" | "security" | "mcp" | null
  >(null);
  const [manualPanelOpen, setManualPanelOpen] = useState(false);
  const [manualPrefill, setManualPrefill] = useState<ManualPrefill | null>(null);
  const [pendingEditEventId, setPendingEditEventId] = useState<number | null>(null);
  const [pendingFmvOpen, setPendingFmvOpen] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return [INITIAL_URL_STATE.hash, window.location.search].some((u) =>
      /[?&]fmv=1(?:&|$)/.test(u)
    );
  });

  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const [privacy, setPrivacy] = useState(false);
  const [themeMode, setThemeMode] = useState<ThemeMode>(() => {
    return (localStorage.getItem("chavanni_theme") as ThemeMode) || "system";
  });
  const [resolvedTheme, setResolvedTheme] = useState<"light" | "dark">("light");

  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [dataHealth, setDataHealth] = useState<DataHealthResponse | null>(null);
  const [holdings, setHoldings] = useState<HoldingDto[]>([]);
  const [holdingsSummary, setHoldingsSummary] = useState<HoldingsSummaryResponse | null>(null);
  const [lots, setLots] = useState<LotDto[]>([]);
  const [events, setEvents] = useState<RecentEventDto[]>([]);
  const [unmatchedSales, setUnmatchedSales] = useState<UnmatchedSaleDto[]>([]);
  const [holdingDetail, setHoldingDetail] = useState<HoldingDetailResponse | null>(null);
  const [gains, setGains] = useState<GainsResponse | null>(null);
  const [harvest, setHarvest] = useState<TaxHarvestResponse | null>(null);
  const [income, setIncome] = useState<IncomeResponse | null>(null);
  const [taxLabels, setTaxLabels] = useState<TaxLabelsResponse | null>(null);
  const [reconcileRows, setReconcileRows] = useState<ReconcileRowDto[]>([]);
  const [doubleCounts, setDoubleCounts] = useState<PossibleDoubleCountDto[]>([]);
  const [lookThrough, setLookThrough] = useState<LookThroughResponse | null>(null);
  const [imports, setImports] = useState<ImportFileDto[]>([]);
  const [jobs, setJobs] = useState<JobRunDto[]>([]);
  const [settingsSummary, setSettingsSummary] = useState<SettingsSummaryResponse | null>(null);
  const [mcpTokens, setMcpTokens] = useState<McpTokenDto[]>([]);
  const [passkeys, setPasskeys] = useState<PasskeyDto[]>([]);
  const [sessions, setSessions] = useState<SessionDto[]>([]);
  const [recoveryKeyStatus, setRecoveryKeyStatus] = useState<RecoveryKeyStatusDto | null>(null);
  const [secretNames, setSecretNames] = useState<string[]>([]);
  const [syncing, setSyncing] = useState(false);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [tabLoading, setTabLoading] = useState(false);
  const [dataEpoch, setDataEpoch] = useState(0);
  const [loadedTabs, setLoadedTabs] = useState<Partial<Record<NavTab, boolean>>>({});

  const epochRef = useRef(0);
  const metaEpochRef = useRef(-1);
  const metaRef = useRef<MetaResponse | null>(null);
  const tabKeyRef = useRef<Partial<Record<NavTab, string>>>({});
  const inflightTabPromiseRef = useRef<Map<string, Promise<void>>>(new Map());
  const healthPromiseRef = useRef<Map<string, Promise<DataHealthResponse>>>(new Map());
  const healthAbortRef = useRef<AbortController | null>(null);
  const liveHealthKeyRef = useRef("");
  const healthLatestRef = useRef<LatestOnly<DataHealthResponse>>(createLatestOnly(() => {}));
  const activeLoadCountRef = useRef(0);
  const gChordRef = useRef<number>(0);

  // Sync URL hash for deep-linking right panel & screen
  useEffect(() => {
    const base = `#${tab}`;
    // Keep a deep-linked instrument in the hash (also when a link opened another tab with it).
    const nextHash = selectedInstrumentId ? `${base}?instrument=${selectedInstrumentId}` : base;
    // Never carry a stale `pan=`/`pan_id=` query forward on a tab change; keep other parameters.
    const { search } = splitPanFromSearch(window.location.search);
    const nextUrl = buildSameOriginUrl(window.location.pathname, search, nextHash);
    const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (current !== nextUrl) {
      try {
        window.history.replaceState(null, "", nextUrl);
      } catch {
        // Keep the current URL rather than crashing the app.
      }
    }
  }, [tab, selectedInstrumentId]);

  // Clean pasted fragments and apply any opaque scope they carry.
  const [hashPanTick, setHashPanTick] = useState(0);
  useEffect(() => {
    const onHashChange = () => {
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
      if (!panRef) return;
      pendingPanRefFromUrl.current = panRef;
      const inst = hash.match(/[?&]instrument=(\d+)/);
      if (inst) setSelectedInstrumentId(Number(inst[1]));
      const nextTab = hash.replace("#", "").split("?")[0] as NavTab;
      if (
        ["overview", "holdings", "health", "tax", "inbox", "reconcile", "overlap", "settings"].includes(nextTab)
      ) {
        setTab(nextTab);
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

  // Apply light/dark/system theme
  useEffect(() => {
    localStorage.setItem("chavanni_theme", themeMode);
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const target = themeMode === "system" ? (mq.matches ? "dark" : "light") : themeMode;
      document.documentElement.setAttribute("data-theme", target);
      setResolvedTheme(target);
    };
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, [themeMode]);

  // Global keyboard shortcuts: Cmd/Ctrl+K, P privacy, ? shortcuts, g+<key> nav chords
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setShortcutsOpen(false);
        setPaletteOpen((v) => !v);
        return;
      }

      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        return;
      }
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
          setTab(target);
          if (target !== "holdings") {
            setSelectedInstrumentId(null);
            setManualPanelOpen(false);
          }
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const loadAuth = useCallback(async () => {
    try {
      const res = await apiJson<AuthStatusResponse>("/api/auth/status");
      setAuth(res);
    } catch {
      setBannerError("Cannot reach Chavanni server.");
    }
  }, []);

  useEffect(() => {
    loadAuth();
  }, [loadAuth]);

  const scopeQs = useCallback(() => {
    const p = new URLSearchParams();
    if (selectedPan) p.set("pan_id", selectedPan);
    if (selectedBucket && selectedBucket !== "all") p.set("bucket", selectedBucket);
    return p.toString();
  }, [selectedPan, selectedBucket]);

  // The scope/epoch this render is showing; a response for any other key is stale even if the
  // next effect has not started its request yet.
  liveHealthKeyRef.current = `${dataEpoch}|${scopeQs()}`;

  // One shared fetch per epoch/scope for the nav count and the Data Health page, so a fix that
  // calls refreshData() updates both without a manual reload. Only the newest request may update
  // the page and badge; older in-flight ones are aborted and their late answers are ignored.
  const loadHealth = useCallback(
    async (epoch: number): Promise<DataHealthResponse> => {
      const qs = scopeQs();
      const key = `${epoch}|${qs}`;
      let p = healthPromiseRef.current.get(key);
      if (!p) {
        healthAbortRef.current?.abort();
        healthPromiseRef.current.clear();
        const controller = new AbortController();
        healthAbortRef.current = controller;
        const accepted = healthLatestRef.current.accept(
          apiJson<DataHealthResponse>(`/api/data-health${qs ? `?${qs}` : ""}`, {
            signal: controller.signal,
          })
        );
        p = accepted
          .then((data) => {
            if (data === null || key !== liveHealthKeyRef.current) {
              const err = new Error("Aborted");
              err.name = "AbortError";
              throw err;
            }
            setDataHealth(data);
            return data;
          })
          .finally(() => {
            healthPromiseRef.current.delete(key);
            if (healthAbortRef.current === controller) healthAbortRef.current = null;
          });
        healthPromiseRef.current.set(key, p);
      }
      return p;
    },
    [scopeQs]
  );

  useEffect(() => {
    if (!auth?.authenticated || auth.scope !== "full") return;
    void loadHealth(dataEpoch).catch(() => {
      // The page shows an inline error when Data Health is the active tab.
    });
  }, [auth, dataEpoch, loadHealth]);

  useEffect(() => {
    if (auth && (!auth.authenticated || auth.scope !== "full")) {
      healthLatestRef.current.cancel();
      healthAbortRef.current?.abort();
      healthAbortRef.current = null;
      healthPromiseRef.current.clear();
    }
  }, [auth]);

  const fetchForTab = useCallback(
    async (targetTab: NavTab, epoch: number, signal?: AbortSignal) => {
      if (!auth?.authenticated || auth.scope !== "full") return;
      const qs = scopeQs();
      const provisionalFy = selectedFy || metaRef.current?.current_fy || currentFyIst();
      const provisionalSig = `${targetTab}|${epoch}|${qs}|${selectedPeriod}|${provisionalFy}`;
      if (
        metaEpochRef.current === epoch &&
        metaRef.current &&
        tabKeyRef.current[targetTab] ===
          (targetTab === "overview"
            ? `${epoch}|${qs}|${selectedPeriod}`
            : targetTab === "holdings" || targetTab === "overlap" || targetTab === "reconcile" || targetTab === "health"
            ? `${epoch}|${qs}`
            : targetTab === "tax"
            ? `${epoch}|${qs}|${provisionalFy}`
            : `${epoch}`)
      ) {
        return;
      }

      const existingPromise = inflightTabPromiseRef.current.get(provisionalSig);
      if (existingPromise && !signal) {
        await existingPromise;
        return;
      }

      const run = async () => {
        setBannerError(null);
        activeLoadCountRef.current += 1;
        setTabLoading(true);
        const reqInit: RequestInit | undefined = signal ? { signal } : undefined;
        try {
          let m = metaRef.current;
          if (!m || metaEpochRef.current !== epoch) {
            m = await apiJson<MetaResponse>("/api/meta", reqInit);
            if (signal?.aborted) return;
            metaRef.current = m;
            metaEpochRef.current = epoch;
            setMeta(m);
          }

          const fyToUse = selectedFy || m.current_fy || currentFyIst();
          if (!selectedFy) setSelectedFy(fyToUse);

          const tabSig =
            targetTab === "overview"
              ? `${epoch}|${qs}|${selectedPeriod}`
              : targetTab === "holdings" || targetTab === "overlap" || targetTab === "reconcile" || targetTab === "health"
              ? `${epoch}|${qs}`
              : targetTab === "tax"
              ? `${epoch}|${qs}|${fyToUse}`
              : `${epoch}`;

          if (tabKeyRef.current[targetTab] !== tabSig) {
            if (targetTab === "overview") {
              const ovQs = new URLSearchParams(qs);
              ovQs.set("period", selectedPeriod);
              const ov = await apiJson<OverviewResponse>(
                `/api/overview?${ovQs.toString()}`,
                reqInit
              );
              if (signal?.aborted) return;
              setOverview(ov);
            } else if (targetTab === "health") {
              await loadHealth(epoch);
              if (signal?.aborted) return;
            } else if (targetTab === "holdings") {
              const [hs, ltList, evList, unmatchedList, sum] = await Promise.all([
                apiJson<HoldingDto[]>(`/api/holdings?${qs}`, reqInit),
                apiJson<LotDto[]>(`/api/lots?${qs}`, reqInit),
                apiJson<RecentEventDto[]>(`/api/events?${qs}`, reqInit),
                apiJson<UnmatchedSaleDto[]>(`/api/unmatched-sales?${qs}`, reqInit),
                apiJson<HoldingsSummaryResponse>(`/api/holdings/summary?${qs}`, reqInit),
              ]);
              if (signal?.aborted) return;
              setHoldings(hs);
              setLots(ltList);
              setEvents(evList);
              setUnmatchedSales(unmatchedList);
              setHoldingsSummary(sum);
            } else if (targetTab === "tax") {
              const bucketQs =
                selectedBucket && selectedBucket !== "all"
                  ? `&bucket=${encodeURIComponent(selectedBucket)}`
                  : "";
              const incPromise = apiJson<IncomeResponse>(
                `/api/income?fy=${encodeURIComponent(fyToUse)}${
                  selectedPan ? `&pan_id=${encodeURIComponent(selectedPan)}` : ""
                }${bucketQs}`,
                reqInit
              );
              const labelsPromise = apiJson<TaxLabelsResponse>(
                `/api/tax-labels?fy=${encodeURIComponent(fyToUse)}`,
                reqInit
              );
              if (selectedPan && fyToUse) {
                const [incRes, gRes, hRes, labelsRes] = await Promise.all([
                  incPromise,
                  apiJson<GainsResponse>(
                    `/api/gains?fy=${encodeURIComponent(fyToUse)}&pan_id=${encodeURIComponent(
                      selectedPan
                    )}${bucketQs}`,
                    reqInit
                  ),
                  apiJson<TaxHarvestResponse>(
                    `/api/gains/harvest?fy=${encodeURIComponent(fyToUse)}&pan_id=${encodeURIComponent(
                      selectedPan
                    )}${bucketQs}`,
                    reqInit
                  ),
                  labelsPromise,
                ]);
                if (signal?.aborted) return;
                setIncome(incRes);
                setGains(gRes);
                setHarvest(hRes);
                setTaxLabels(labelsRes);
              } else {
                const [incRes, labelsRes] = await Promise.all([incPromise, labelsPromise]);
                if (signal?.aborted) return;
                setIncome(incRes);
                setGains(null);
                setHarvest(null);
                setTaxLabels(labelsRes);
              }
            } else if (targetTab === "inbox") {
              const [impList, jobList, setSum] = await Promise.all([
                apiJson<ImportFileDto[]>("/api/imports", reqInit),
                apiJson<JobRunDto[]>("/api/jobs", reqInit),
                apiJson<SettingsSummaryResponse>("/api/settings/summary", reqInit),
              ]);
              if (signal?.aborted) return;
              setImports(impList);
              setJobs(jobList);
              setSettingsSummary(setSum);
            } else if (targetTab === "reconcile") {
              const [rec, doubles] = await Promise.all([
                apiJson<ReconcileRowDto[]>(`/api/reconcile${qs ? `?${qs}` : ""}`, reqInit),
                apiJson<PossibleDoubleCountDto[]>(
                  `/api/reconcile/possible-double-counts${qs ? `?${qs}` : ""}`,
                  reqInit
                ),
              ]);
              if (signal?.aborted) return;
              setReconcileRows(rec);
              setDoubleCounts(doubles);
            } else if (targetTab === "overlap") {
              const ltRes = await apiJson<LookThroughResponse>(
                `/api/analytics/look-through?${qs}`,
                reqInit
              );
              if (signal?.aborted) return;
              setLookThrough(ltRes);
            } else if (targetTab === "settings") {
              const [setSum, tokList, pkList, secList, jobList, sessList, recStatus] = await Promise.all([
                apiJson<SettingsSummaryResponse>("/api/settings/summary", reqInit),
                apiJson<McpTokenDto[]>("/api/settings/mcp-tokens", reqInit),
                apiJson<PasskeyDto[]>("/api/settings/passkeys", reqInit),
                apiJson<string[]>("/api/settings/secrets", reqInit),
                apiJson<JobRunDto[]>("/api/jobs", reqInit),
                apiJson<SessionDto[]>("/api/settings/sessions", reqInit),
                apiJson<RecoveryKeyStatusDto>("/api/settings/recovery-key", reqInit),
              ]);
              if (signal?.aborted) return;
              setSessions(sessList);
              setRecoveryKeyStatus(recStatus);
              setSettingsSummary(setSum);
              setMcpTokens(tokList);
              setPasskeys(pkList);
              setSecretNames(secList);
              setJobs(jobList);
            }

            tabKeyRef.current[targetTab] = tabSig;
          }

          setLoadedTabs((prev) => (prev[targetTab] ? prev : { ...prev, [targetTab]: true }));
        } catch (err) {
          if ((err as { name?: string })?.name === "AbortError") return;
          setBannerError(err instanceof Error ? err.message : "Failed to load portfolio data");
        } finally {
          inflightTabPromiseRef.current.delete(provisionalSig);
          activeLoadCountRef.current = Math.max(0, activeLoadCountRef.current - 1);
          setTabLoading(activeLoadCountRef.current > 0);
        }
      };

      const p = run();
      inflightTabPromiseRef.current.set(provisionalSig, p);
      await p;
    },
    [auth, scopeQs, selectedPeriod, selectedPan, selectedBucket, selectedFy, loadHealth]
  );

  const refreshData = useCallback(async () => {
    const nextEpoch = epochRef.current + 1;
    epochRef.current = nextEpoch;
    setDataEpoch(nextEpoch);
    await fetchForTab(tab, nextEpoch);
  }, [fetchForTab, tab]);

  useEffect(() => {
    const ac = new AbortController();
    fetchForTab(tab, dataEpoch, ac.signal);
    return () => ac.abort();
  }, [fetchForTab, tab, dataEpoch]);

  useEffect(() => {
    if (!auth?.authenticated || selectedInstrumentId === null) {
      setHoldingDetail(null);
      return;
    }
    const ac = new AbortController();
    const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
    apiJson<HoldingDetailResponse>(`/api/holdings/${selectedInstrumentId}${qs}`, {
      signal: ac.signal,
    })
      .then((res) => {
        if (!ac.signal.aborted) setHoldingDetail(res);
      })
      .catch((err) => {
        if ((err as { name?: string })?.name !== "AbortError") setHoldingDetail(null);
      });
    return () => ac.abort();
  }, [auth, selectedInstrumentId, selectedPan, dataEpoch]);

  const handleSyncAll = useCallback(async () => {
    setSyncing(true);
    setBannerError(null);
    try {
      const res = await apiJson<{ summary?: { sync_benchmark?: { error?: string } } }>(
        "/api/jobs/sync-all/run",
        { method: "POST" }
      );
      await refreshData();
      if (res?.summary?.sync_benchmark?.error) {
        setBannerError(
          `AMFI & NSE synced, but Nifty 50 benchmark failed: ${res.summary.sync_benchmark.error}`
        );
      }
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : "Sync failed");
    } finally {
      setSyncing(false);
    }
  }, [refreshData]);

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
          pan: panById(metaRef.current?.pans || [], selectedPan)?.pan || null,
          ignore_future_imports: ignoreFutureImports,
          clear_snapshots: true,
        }),
      });
      if (selectedInstrumentId === instrumentId) {
        setSelectedInstrumentId(null);
      }
      await refreshData();
    },
    [refreshData, selectedInstrumentId, selectedPan]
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
    if (pid && metaRef.current?.pans.some((p) => p.pan_id === pid)) setSelectedPan(pid);
    const tabParam = params.get("tab");
    if (target === "inbox" && (tabParam === "upload" || tabParam === "history" || tabParam === "jobs")) {
      setInboxSubTab(tabParam);
    }
    if (target === "settings") {
      if (
        tabParam === "family" ||
        tabParam === "system" ||
        tabParam === "security" ||
        tabParam === "mcp"
      ) {
        setSettingsSubTabRequest(tabParam);
      } else {
        setSettingsSubTabRequest(null);
      }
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
      setPendingFmvOpen(target === "holdings" && instId !== null && params.get("fmv") === "1");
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
      setPendingFmvOpen(false);
      setManualPanelOpen(false);
      setBonusCreditOpen(null);
    }
    setTab(target);
  }, []);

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

  const qualityUi = useMemo(
    () => ({ privacy, navigate: navigateQualityPath }),
    [privacy, navigateQualityPath]
  );

  const navBadges = useMemo<Partial<Record<NavTab, NavBadge>>>(() => {
    const out: Partial<Record<NavTab, NavBadge>> = {};
    const staleCount = overview?.freshness_chips.filter((c) => c.stale).length || 0;
    if (staleCount > 0) {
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
  }, [overview, reconcileRows, loadedTabs.reconcile, dataHealth]);

  if (auth === null) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[var(--cv-surface)] text-[var(--cv-ink-muted)] text-[14px]">
        Loading Chavanni…
      </div>
    );
  }

  if (!auth.authenticated || auth.scope !== "full") {
    return (
      <AuthScreen
        hasPasskeys={auth.has_passkeys}
        rpId={auth.rp_id ?? ""}
        webauthnError={auth.webauthn_error ?? null}
        scope={auth.scope}
        themeMode={themeMode}
        onCycleTheme={() =>
          setThemeMode((m) => (m === "system" ? "light" : m === "light" ? "dark" : "system"))
        }
        onAuthenticated={loadAuth}
      />
    );
  }

  const pans = meta?.pans || [];

  const activeRightPanel =
    tab === "holdings" && manualPanelOpen ? (
      <ManualEventPanel
        open={true}
        pans={pans}
        prefill={manualPrefill}
        onClose={() => {
          setManualPanelOpen(false);
          setManualPrefill(null);
        }}
        onAddManualEvent={async (payload) => {
          await apiJson("/api/manual-events", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          await refreshData();
        }}
      />
    ) : (tab === "holdings" || tab === "tax") && holdingDetail !== null ? (
      <HoldingDetailPanel
        detail={holdingDetail}
        selectedPan={selectedPan}
        privacy={privacy}
        allotmentLeadDays={meta?.corporate_action_allotment_lead_days ?? 0}
        themeKey={resolvedTheme}
        onClose={() => {
          setSelectedInstrumentId(null);
          setBonusCreditOpen(null);
          setPendingEditEventId(null);
          setPendingFmvOpen(false);
        }}
        openBonusCreditDate={
          bonusCreditOpen &&
          (bonusCreditOpen.instrumentId === null ||
            bonusCreditOpen.instrumentId === holdingDetail?.holding.instrument_id)
            ? bonusCreditOpen.date
            : null
        }
        onOpenedBonusCredit={() => setBonusCreditOpen(null)}
        onQuickAddTransaction={(holding) => {
          setSelectedInstrumentId(null);
          setBonusCreditOpen(null);
          setPendingFmvOpen(false);
          setManualPrefill({
            kind: holding.kind,
            name: holding.name,
            isin: holding.isin || "",
            ticker: holding.ticker || "",
            price: holding.latest_price || "",
          });
          setManualPanelOpen(true);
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
        openFmv={
          pendingFmvOpen && holdingDetail.holding.instrument_id === selectedInstrumentId
        }
        onFmvOpenHandled={() => setPendingFmvOpen(false)}
        onFmvChanged={refreshData}
        pans={pans}
      />
    ) : undefined;

  return (
    <QualityUiContext.Provider value={qualityUi}>
    <AppShell
      activeTab={tab}
      onSelectTab={(t) => {
        setSettingsSubTabRequest(null);
        setTab(t);
        if (t !== "holdings") {
          setSelectedInstrumentId(null);
          setPendingEditEventId(null);
          setPendingFmvOpen(false);
          setManualPanelOpen(false);
        }
      }}
      pans={pans}
      selectedPan={selectedPan}
      onSelectPan={setSelectedPan}
      selectedBucket={selectedBucket}
      onSelectBucket={setSelectedBucket}
      privacy={privacy}
      onTogglePrivacy={() => setPrivacy((v) => !v)}
      themeMode={themeMode}
      onCycleTheme={() =>
        setThemeMode((m) => (m === "system" ? "light" : m === "light" ? "dark" : "system"))
      }
      onOpenCommandPalette={() => {
        setShortcutsOpen(false);
        setPaletteOpen(true);
      }}
      onOpenShortcuts={() => {
        setPaletteOpen(false);
        setShortcutsOpen(true);
      }}
      badges={navBadges}
      onLogout={async () => {
        try {
          await fetch("/api/auth/logout", { method: "POST" });
        } finally {
          epochRef.current = 0;
          metaEpochRef.current = -1;
          metaRef.current = null;
          tabKeyRef.current = {};
          inflightTabPromiseRef.current.clear();
          activeLoadCountRef.current = 0;
          setDataEpoch(0);
          setLoadedTabs({});
          setTabLoading(false);
          setMeta(null);
          setOverview(null);
          setDataHealth(null);
          healthLatestRef.current.cancel();
          healthAbortRef.current?.abort();
          healthAbortRef.current = null;
          healthPromiseRef.current.clear();
          setSettingsSubTabRequest(null);
          setHoldings([]);
          setHoldingsSummary(null);
          setLots([]);
          setEvents([]);
          setUnmatchedSales([]);
          setHoldingDetail(null);
          setGains(null);
          setHarvest(null);
          setIncome(null);
          setReconcileRows([]);
          setDoubleCounts([]);
          setLookThrough(null);
          setImports([]);
          setJobs([]);
          setSettingsSummary(null);
          setMcpTokens([]);
          setPasskeys([]);
          setSecretNames([]);
          setBannerError(null);
          await loadAuth();
        }
      }}
      loading={tabLoading}
      rightPanel={activeRightPanel}
    >
      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        shortcutsOpen={shortcutsOpen}
        onCloseShortcuts={() => setShortcutsOpen(false)}
        pans={pans}
        selectedPan={selectedPan}
        privacy={privacy}
        themeMode={themeMode}
        holdings={holdings}
        onNavigate={(nextTab, extra) => {
          setTab(nextTab);
          if (extra?.instrumentId) {
            setManualPanelOpen(false);
            setSelectedInstrumentId(extra.instrumentId);
          } else if (nextTab !== "holdings") {
            setSelectedInstrumentId(null);
            setManualPanelOpen(false);
          }
        }}
        onSelectPan={setSelectedPan}
        onOpenManual={() => {
          setTab("holdings");
          setSelectedInstrumentId(null);
          setManualPrefill(null);
          setManualPanelOpen(true);
        }}
        onSyncAll={handleSyncAll}
        onTogglePrivacy={() => setPrivacy((v) => !v)}
        onCycleTheme={() =>
          setThemeMode((m) => (m === "system" ? "light" : m === "light" ? "dark" : "system"))
        }
      />

      {bannerError && (
        <div
          role="alert"
          className="mb-4 p-3 rounded-[8px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]"
        >
          {bannerError}
        </div>
      )}

      {!loadedTabs[tab] ? (
        <LoadingCard message={TAB_LOADING_LABELS[tab]} />
      ) : (
        <>
          {tab === "overview" && overview && (
            <OverviewPage
              data={overview}
              privacy={privacy}
              themeKey={resolvedTheme}
              syncing={syncing}
              selectedPeriod={selectedPeriod}
              onSelectPeriod={setSelectedPeriod}
              onOpenManual={() => {
                setTab("holdings");
                setSelectedInstrumentId(null);
                setManualPrefill(null);
                setManualPanelOpen(true);
              }}
              onNavigate={(nextTab, extra) => {
                if (extra?.panId) setSelectedPan(extra.panId);
                if (extra?.instrumentId) setSelectedInstrumentId(extra.instrumentId);
                if (extra?.inboxTab) setInboxSubTab(extra.inboxTab);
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
              onNavigate={navigateQualityPath}
            />
          )}

          {tab === "holdings" && (
            <HoldingsPage
              holdings={holdings}
              lots={lots}
              events={events}
              unmatchedSales={unmatchedSales}
              selectedPan={selectedPan}
              selectedInstrumentId={selectedInstrumentId}
              privacy={privacy}
              onSelectInstrument={(id) => {
                setManualPanelOpen(false);
                setPendingFmvOpen(false);
                setSelectedInstrumentId(id);
              }}
              onOpenManualPanel={() => {
                setSelectedInstrumentId(null);
                setPendingFmvOpen(false);
                setManualPrefill(null);
                setManualPanelOpen(true);
              }}
              onOpenInbox={() => {
                setSelectedInstrumentId(null);
                setPendingFmvOpen(false);
                setManualPanelOpen(false);
                setTab("inbox");
              }}
              onEditEvent={handleEditEvent}
              onDeleteEvent={handleDeleteEvent}
              onBulkDeleteEvents={handleBulkDeleteEvents}
              onRemoveInstrument={handleRemoveInstrument}
              summary={holdingsSummary}
            />
          )}

          {tab === "tax" && (
            <TaxPage
              pans={pans}
              selectedPan={selectedPan}
              onSelectPan={setSelectedPan}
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
              themeKey={resolvedTheme}
              onEditEvent={handleEditEvent}
              onOpenTaxClass={(instrumentId) => {
                setManualPanelOpen(false);
                setPendingFmvOpen(false);
                setSelectedInstrumentId(instrumentId);
              }}
            />
          )}

          {tab === "inbox" && (
            <InboxPage
              imports={imports}
              jobs={jobs}
              pans={pans}
              accounts={meta?.accounts || []}
              scheduledJobs={settingsSummary?.scheduled_jobs || []}
              staleChips={overview?.freshness_chips.filter((c) => c.stale) || []}
              activeSubTab={inboxSubTab}
              onChangeSubTab={setInboxSubTab}
              privacy={privacy}
              onNavigateSettings={() => setTab("settings")}
              onPreview={async (fd) =>
                apiJson<ImportPreviewResponse>("/api/imports/preview", {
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
                skipRefresh
              ) => {
                const res = await apiJson<{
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
                  }),
                });
                if (!skipRefresh) {
                  await refreshData();
                  void fetchForTab("overview", epochRef.current);
                }
                return res;
              }}
              onBatchComplete={async () => {
                await refreshData();
                void fetchForTab("overview", epochRef.current);
              }}
              onReverseImport={async (id) => {
                const res = await apiJson<ReverseImportDto>(`/api/imports/${id}/reverse`, {
                  method: "POST",
                });
                await refreshData();
                void fetchForTab("overview", epochRef.current);
                return res.decisions;
              }}
              onRunJob={async (jobName) => {
                await apiJson(`/api/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST" });
                await refreshData();
                void fetchForTab("overview", epochRef.current);
              }}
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
              themeKey={resolvedTheme}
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
              initialSubTab={settingsSubTabRequest ?? undefined}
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
              onCreateMcpToken={async (label, expiresInDays, panIds) => {
                const res = await apiJson<McpTokenCreatedResponse>("/api/settings/mcp-tokens", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    label,
                    expires_in_days: expiresInDays,
                    pan_ids: panIds,
                  }),
                });
                await refreshData();
                return res;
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
                await apiJson(`/api/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST" });
                await refreshData();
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
              onRefresh={refreshData}
            />
          )}
        </>
      )}
    </AppShell>
    </QualityUiContext.Provider>
  );
};
