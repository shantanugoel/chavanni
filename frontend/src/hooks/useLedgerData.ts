import { useCallback, useEffect, useRef, useState } from "react";
import type { components } from "../api/schema";
import type { NavTab } from "../components/shell/AppShell";
import { apiJson } from "../lib/api";
import { createLatestOnly, type LatestOnly } from "../lib/dataHealth";
import { currentFyIst } from "../lib/istDate";

type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];
type MetaResponse = components["schemas"]["MetaResponse"];
type OverviewResponse = components["schemas"]["OverviewResponse"];
type HoldingDto = components["schemas"]["HoldingDto"];
type HoldingsSummaryResponse = components["schemas"]["HoldingsSummaryResponse"];
type LotDto = components["schemas"]["LotDto"];
type RecentEventDto = components["schemas"]["RecentEventDto"];
type UnmatchedSaleDto = components["schemas"]["UnmatchedSaleDto"];
type GainsResponse = components["schemas"]["GainsResponse"];
type TaxHarvestResponse = components["schemas"]["TaxHarvestResponse"];
type ReconcileRowDto = components["schemas"]["ReconcileRowDto"];
type PossibleDoubleCountDto = components["schemas"]["PossibleDoubleCountDto"];
type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type ImportFileDto = components["schemas"]["ImportFileDto"];
type JobRunDto = components["schemas"]["JobRunDto"];
type IncomeResponse = components["schemas"]["IncomeResponse"];
type TaxLabelsResponse = components["schemas"]["TaxLabelsResponse"];
type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];
type McpTokenDto = components["schemas"]["McpTokenDto"];
type PasskeyDto = components["schemas"]["PasskeyDto"];
type SessionDto = components["schemas"]["SessionDto"];
type RecoveryKeyStatusDto = components["schemas"]["RecoveryKeyStatusDto"];
type DataHealthResponse = components["schemas"]["DataHealthResponse"];

export interface UseLedgerDataParams {
  auth: AuthStatusResponse | null;
  tab: NavTab;
  selectedPan: string;
  selectedBucket: string;
  selectedPeriod: string;
  selectedFy: string;
  setSelectedFy: (fy: string) => void;
  setBannerError: (message: string | null) => void;
}

/**
 * All ledger/tab data loading, caching by scope/period/FY and refresh handling.
 * Keeps the fetch signatures and abort/staleness rules that App.tsx used directly.
 */
export function useLedgerData({
  auth,
  tab,
  selectedPan,
  selectedBucket,
  selectedPeriod,
  selectedFy,
  setSelectedFy,
  setBannerError,
}: UseLedgerDataParams) {
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [dataHealth, setDataHealth] = useState<DataHealthResponse | null>(null);
  const [holdings, setHoldings] = useState<HoldingDto[]>([]);
  const [holdingsSummary, setHoldingsSummary] = useState<HoldingsSummaryResponse | null>(null);
  const [lots, setLots] = useState<LotDto[]>([]);
  const [events, setEvents] = useState<RecentEventDto[]>([]);
  const [unmatchedSales, setUnmatchedSales] = useState<UnmatchedSaleDto[]>([]);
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
  const [tabLoading, setTabLoading] = useState(false);
  const [tabError, setTabError] = useState<string | null>(null);
  const [dataEpoch, setDataEpoch] = useState(0);
  const [loadedTabs, setLoadedTabs] = useState<Partial<Record<NavTab, boolean>>>({});

  const epochRef = useRef(0);
  const metaEpochRef = useRef(-1);
  const metaRef = useRef<MetaResponse | null>(null);
  const tabKeyRef = useRef<Partial<Record<NavTab, string>>>({});
  const inflightTabPromiseRef = useRef<
    Map<string, { promise: Promise<void>; hasSignal: boolean }>
  >(new Map());
  const requestSeqRef = useRef(0);
  const answeredRequestRef = useRef<Map<string, number>>(new Map());
  const healthPromiseRef = useRef<Map<string, Promise<DataHealthResponse>>>(new Map());
  const healthAbortRef = useRef<AbortController | null>(null);
  const liveHealthKeyRef = useRef("");
  const healthLatestRef = useRef<LatestOnly<DataHealthResponse>>(createLatestOnly(() => {}));
  const activeLoadCountRef = useRef(0);
  const activeTabRef = useRef(tab);
  activeTabRef.current = tab;

  const scopeQs = useCallback(() => {
    const p = new URLSearchParams();
    if (selectedPan) p.set("pan_id", selectedPan);
    if (selectedBucket && selectedBucket !== "all") p.set("bucket", selectedBucket);
    return p.toString();
  }, [selectedPan, selectedBucket]);

  // The scope/epoch this render is showing; a response for any other key is stale even if the
  // next effect has not started its request yet.
  liveHealthKeyRef.current = `${dataEpoch}|${scopeQs()}`;
  const liveScopeRef = useRef(scopeQs());
  liveScopeRef.current = scopeQs();
  const liveContextRef = useRef({
    qs: scopeQs(),
    period: selectedPeriod,
    fy: selectedFy,
  });
  liveContextRef.current = { qs: scopeQs(), period: selectedPeriod, fy: selectedFy };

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
        if (targetTab === activeTabRef.current) setTabError(null);
        return;
      }

      const existing = inflightTabPromiseRef.current.get(provisionalSig);
      // A refresh and the data effect can ask for the same page together; wait for the request
      // already running. A new effect with an abort signal still starts when the old request had
      // one, because that older effect was aborted.
      if (existing && (!signal || !existing.hasSignal)) {
        await existing.promise;
        return;
      }

      const entry: { promise: Promise<void>; hasSignal: boolean } = {
        promise: Promise.resolve(),
        hasSignal: Boolean(signal),
      };
      const run = async () => {
        const runPeriod = selectedPeriod;
        const runFy = selectedFy;
        const stillCurrent = () => {
          const live = liveContextRef.current;
          if (qs !== live.qs) return false;
          if (targetTab === "overview" && runPeriod !== live.period) return false;
          if (targetTab === "tax" && runFy && runFy !== live.fy) return false;
          return true;
        };
        const requestScopeKey =
          targetTab === "overview"
            ? `overview|${qs}|${runPeriod}`
            : targetTab === "tax"
            ? `tax|${qs}|${runFy}`
            : `${targetTab}|${qs}`;
        const requestId = ++requestSeqRef.current;
        const canApply = () => {
          if (!stillCurrent()) return false;
          const answered = answeredRequestRef.current.get(requestScopeKey) ?? 0;
          return requestId >= answered;
        };
        const markAnswered = () => {
          const answered = answeredRequestRef.current.get(requestScopeKey) ?? 0;
          if (requestId > answered) answeredRequestRef.current.set(requestScopeKey, requestId);
        };
        let tabSig = provisionalSig;
        setBannerError(null);
        if (targetTab === activeTabRef.current) setTabError(null);
        activeLoadCountRef.current += 1;
        setTabLoading(true);
        const reqInit: RequestInit | undefined = signal ? { signal } : undefined;
        try {
          let m = metaRef.current;
          if (!m || metaEpochRef.current !== epoch) {
            m = await apiJson<MetaResponse>("/api/meta", reqInit);
            if (signal?.aborted || !canApply()) return;
            metaRef.current = m;
            metaEpochRef.current = epoch;
            setMeta(m);
          }

          const fyToUse = selectedFy || m.current_fy || currentFyIst();
          if (!selectedFy) setSelectedFy(fyToUse);

          tabSig =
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
              if (signal?.aborted || !canApply()) return;
              setOverview(ov);
            } else if (targetTab === "health") {
              await loadHealth(epoch);
              if (signal?.aborted || !canApply()) return;
            } else if (targetTab === "holdings") {
              const [hs, ltList, evList, unmatchedList, sum] = await Promise.all([
                apiJson<HoldingDto[]>(`/api/holdings?${qs}`, reqInit),
                apiJson<LotDto[]>(`/api/lots?${qs}`, reqInit),
                apiJson<RecentEventDto[]>(`/api/events?${qs}`, reqInit),
                apiJson<UnmatchedSaleDto[]>(`/api/unmatched-sales?${qs}`, reqInit),
                apiJson<HoldingsSummaryResponse>(`/api/holdings/summary?${qs}`, reqInit),
              ]);
              if (signal?.aborted || !canApply()) return;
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
                if (signal?.aborted || !canApply()) return;
                setIncome(incRes);
                setGains(gRes);
                setHarvest(hRes);
                setTaxLabels(labelsRes);
              } else {
                const [incRes, labelsRes] = await Promise.all([incPromise, labelsPromise]);
                if (signal?.aborted || !canApply()) return;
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
              if (signal?.aborted || !canApply()) return;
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
              if (signal?.aborted || !canApply()) return;
              setReconcileRows(rec);
              setDoubleCounts(doubles);
            } else if (targetTab === "overlap") {
              const ltRes = await apiJson<LookThroughResponse>(
                `/api/analytics/look-through?${qs}`,
                reqInit
              );
              if (signal?.aborted || !canApply()) return;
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
              if (signal?.aborted || !canApply()) return;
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

          markAnswered();
          setLoadedTabs((prev) => (prev[targetTab] ? prev : { ...prev, [targetTab]: true }));
          if (targetTab === activeTabRef.current) setTabError(null);
        } catch (err) {
          if ((err as { name?: string })?.name === "AbortError") return;
          if (!canApply()) return;
          if (tabKeyRef.current[targetTab] === tabSig) return;
          markAnswered();
          const message =
            err instanceof Error ? err.message : "Chavanni can't be reached.";
          // A background refresh for another tab must not put its error over the open page.
          if (targetTab === activeTabRef.current) setTabError(message);
        } finally {
          if (inflightTabPromiseRef.current.get(provisionalSig) === entry) {
            inflightTabPromiseRef.current.delete(provisionalSig);
          }
          activeLoadCountRef.current = Math.max(0, activeLoadCountRef.current - 1);
          setTabLoading(activeLoadCountRef.current > 0);
        }
      };

      const p = run();
      entry.promise = p;
      inflightTabPromiseRef.current.set(provisionalSig, entry);
      await p;
    },
    [
      auth,
      scopeQs,
      selectedPeriod,
      selectedPan,
      selectedBucket,
      selectedFy,
      setSelectedFy,
      setBannerError,
      loadHealth,
    ]
  );

  const refreshData = useCallback(async () => {
    const nextEpoch = epochRef.current + 1;
    epochRef.current = nextEpoch;
    setDataEpoch(nextEpoch);
    await fetchForTab(tab, nextEpoch);
  }, [fetchForTab, tab]);

  const refreshAfterWrite = useCallback(async () => {
    await refreshData();
    void fetchForTab("overview", epochRef.current);
  }, [refreshData, fetchForTab]);

  useEffect(() => {
    const ac = new AbortController();
    void fetchForTab(tab, dataEpoch, ac.signal);
    return () => ac.abort();
  }, [fetchForTab, tab, dataEpoch]);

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
  }, [refreshData, setBannerError]);

  const hasPan = useCallback(
    (panId: string) => !!metaRef.current?.pans.some((p) => p.pan_id === panId),
    []
  );

  const resetData = useCallback(() => {
    epochRef.current = 0;
    metaEpochRef.current = -1;
    metaRef.current = null;
    tabKeyRef.current = {};
    inflightTabPromiseRef.current.clear();
    answeredRequestRef.current.clear();
    activeLoadCountRef.current = 0;
    healthLatestRef.current.cancel();
    healthAbortRef.current?.abort();
    healthAbortRef.current = null;
    healthPromiseRef.current.clear();
    setDataEpoch(0);
    setLoadedTabs({});
    setTabLoading(false);
    setTabError(null);
    setSyncing(false);
    setMeta(null);
    setOverview(null);
    setDataHealth(null);
    setHoldings([]);
    setHoldingsSummary(null);
    setLots([]);
    setEvents([]);
    setUnmatchedSales([]);
    setGains(null);
    setHarvest(null);
    setIncome(null);
    setTaxLabels(null);
    setReconcileRows([]);
    setDoubleCounts([]);
    setLookThrough(null);
    setImports([]);
    setJobs([]);
    setSettingsSummary(null);
    setMcpTokens([]);
    setPasskeys([]);
    setSessions([]);
    setRecoveryKeyStatus(null);
    setSecretNames([]);
  }, []);

  const currentQscope = scopeQs();
  const loadedKey = tabKeyRef.current[tab];
  const loadedParts = loadedKey === undefined ? null : loadedKey.split("|");
  // The loaded scope is the person + bucket query (index 1 of the key) for scoped tabs.
  const loadedScope =
    loadedParts === null
      ? null
      : tab === "inbox" || tab === "settings"
      ? ""
      : loadedParts[1] ?? "";
  // When the person or scope changed, old figures must never stand under the new scope.
  // Period/FY changes keep the page (marked as earlier choice if that load fails) so controls
  // such as the Tax year and person pickers stay usable while the new answer loads.
  const scopedTab = tab !== "inbox" && tab !== "settings";
  const tabDataStaleForChoice =
    scopedTab &&
    loadedTabs[tab] === true &&
    loadedScope !== null &&
    loadedScope !== currentQscope;

  return {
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
    jobs,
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
    dataEpoch,
    loadedTabs,
    refreshData,
    refreshAfterWrite,
    fetchTab: fetchForTab,
    handleSyncAll,
    hasPan,
    resetData,
  };
}
