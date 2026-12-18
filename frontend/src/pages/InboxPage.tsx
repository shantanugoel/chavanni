import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  Eye,
  EyeOff,
  Play,
  RotateCcw,
  Upload,
  X,
} from "lucide-react";
import React, { useRef, useState } from "react";
import type { components } from "../api/schema";
import { Money } from "../components/money/Money";
import { jobScheduleText } from "../lib/cron";
import { formatIst, lastCheckedLabel, pricesAsOfLabel } from "../lib/istDate";
import { maskPan, panOptionLabel } from "../lib/pan";

type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];
type ImportFileDto = components["schemas"]["ImportFileDto"];
type UndoDecisionDto = components["schemas"]["UndoDecisionDto"];
type JobRunDto = components["schemas"]["JobRunDto"];
type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];
type FreshnessChipDto = components["schemas"]["FreshnessChipDto"];
type ScheduledJobDto = components["schemas"]["ScheduledJobDto"];

export type InboxSubTab = "upload" | "history" | "jobs";

export interface InboxPageProps {
  imports: ImportFileDto[];
  jobs: JobRunDto[];
  pans: PanDto[];
  accounts: AccountDto[];
  scheduledJobs?: ScheduledJobDto[];
  staleChips?: FreshnessChipDto[];
  activeSubTab?: InboxSubTab;
  onChangeSubTab?: (tab: InboxSubTab) => void;
  privacy: boolean;
  onNavigateSettings?: () => void;
  onPreview: (formData: FormData) => Promise<ImportPreviewResponse>;
  onCommit: (
    previewToken: string,
    panConfirmations: Record<string, string>,
    includeConflicts: boolean,
    conflictResolutions: Record<number, string>,
    depositoryAnswers: Record<string, string>,
    accountOverrides: Record<string, number>,
    skipRefresh?: boolean
  ) => Promise<{
    inserted_events: number;
    skipped_duplicates: number;
    inserted_snapshots: number;
    settled_events?: number;
    settled_stored_rows?: number;
  }>;
  onBatchComplete?: () => Promise<void>;
  onReverseImport: (importId: number) => Promise<UndoDecisionDto[]>;
  onRunJob: (jobName: string) => Promise<void>;
}

interface BatchItem {
  id: string;
  file: File;
  preview: ImportPreviewResponse | null;
  error: string | null;
  conflictResolutions: Record<number, string>;
  depositoryAnswers: Record<string, string>;
  commitResult: {
    inserted_events: number;
    skipped_duplicates: number;
    inserted_snapshots: number;
    settled_events?: number;
    settled_stored_rows?: number;
  } | null;
  commitError: string | null;
}

function fileId(f: File): string {
  return `${f.name}:${f.size}:${f.lastModified}`;
}

const JOB_LIST: Array<{ name: string; label: string; onDemand?: boolean }> = [
  { name: "sync-nav", label: "AMFI Daily NAVs (NAVAll.txt)" },
  { name: "sync-bhavcopy", label: "NSE UDiFF CM Bhavcopy" },
  {
    name: "sync-equity-metadata",
    label: "NSE Stock Sector & Market Cap",
    onDemand: true,
  },
  {
    name: "sync-historical-nav",
    label: "Bulk Historical MF NAVs + 2018 FMV",
    onDemand: true,
  },
  {
    name: "sync-historical-equity",
    label: "Historical Stock & ETF Prices",
    onDemand: true,
  },
  { name: "sync-mf-portfolios", label: "MF Monthly Holdings (Look-through)" },
  { name: "sync-benchmark", label: "Nifty 50 Benchmark Index" },
  { name: "backup", label: "SQLite WAL Backup & Integrity Check" },
];

type DiffFilter =
  | "all"
  | "new"
  | "already_counted"
  | "settles"
  | "question"
  | "conflict"
  | "duplicate";

export const InboxPage: React.FC<InboxPageProps> = ({
  imports,
  jobs,
  pans,
  accounts,
  scheduledJobs = [],
  staleChips = [],
  activeSubTab,
  onChangeSubTab,
  privacy,
  onNavigateSettings,
  onPreview,
  onCommit,
  onBatchComplete,
  onReverseImport,
  onRunJob,
}) => {
  const [localSubTab, setLocalSubTab] = useState<InboxSubTab>("upload");
  const subTab = activeSubTab ?? localSubTab;
  const setSubTab = (next: InboxSubTab) => {
    setLocalSubTab(next);
    onChangeSubTab?.(next);
  };
  const [files, setFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [password, setPassword] = useState("");
  const [sourceKind, setSourceKind] = useState("");
  const [stepText, setStepText] = useState<string | null>(null);
  const [batchItems, setBatchItems] = useState<BatchItem[]>([]);
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [diffFilter, setDiffFilter] = useState<Record<string, DiffFilter>>({});
  const [panMap, setPanMap] = useState<Record<string, string>>({});
  const [customPanAccounts, setCustomPanAccounts] = useState<Record<string, boolean>>({});
  // A PAN found in a statement (or typed) stays masked until revealed; privacy mode always masks.
  const [revealedPanInputs, setRevealedPanInputs] = useState<Record<string, boolean>>({});
  const [accountOverrides, setAccountOverrides] = useState<Record<string, number>>({});
  const [commitResult, setCommitResult] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [runningJob, setRunningJob] = useState<string | null>(null);
  const [guideOpen, setGuideOpen] = useState(false);
  const [confirmReverseId, setConfirmReverseId] = useState<number | null>(null);
  // What the last undo decided that nobody was asked about, said in words.
  const [undoDecisions, setUndoDecisions] = useState<UndoDecisionDto[]>([]);
  const previewSeqRef = useRef(0);

  const repreviewWithPanMap = async (nextPanMap: Record<string, string>) => {
    const targets = batchItems.filter(
      (item) => item.preview && !item.preview.already_imported && !item.commitResult
    );
    if (targets.length === 0) return;
    const seq = ++previewSeqRef.current;
    setPreviewing(true);
    try {
      const patched: Record<string, ImportPreviewResponse> = {};
      for (const item of targets) {
        const current = item.preview;
        if (!current) continue;
        const confs: Record<string, string> = {};
        for (const acc of current.unconfirmed_accounts) {
          const val = (nextPanMap[acc.account_key] || "").trim().toUpperCase();
          if (val) confs[acc.account_key] = val;
        }
        const fd = new FormData();
        fd.append("file", item.file);
        if (password) fd.append("password", password);
        if (sourceKind) fd.append("source_kind", sourceKind);
        if (Object.keys(confs).length > 0) {
          fd.append("pan_confirmations", JSON.stringify(confs));
        }
        try {
          patched[item.id] = await onPreview(fd);
        } catch (err) {
          setBatchItems((cur) =>
            cur.map((it) =>
              it.id === item.id
                ? {
                    ...it,
                    error: err instanceof Error ? err.message : "Failed to parse file",
                  }
                : it
            )
          );
        }
      }
      if (seq !== previewSeqRef.current) return;
      setBatchItems((cur) =>
        cur.map((it) => {
          const res = patched[it.id];
          if (!res) return it;
          const nextResolutions: Record<number, string> = {};
          for (const d of res.diff_events) {
            const rowIdx = d.row_index ?? 0;
            const old = it.conflictResolutions[rowIdx];
            if (d.status === "conflict") {
              nextResolutions[rowIdx] =
                old && ["skip", "keep_both", "replace_existing"].includes(old)
                  ? old
                  : "skip";
            }
          }
          const nextDepositoryAnswers: Record<string, string> = {};
          for (const g of res.depository_groups ?? []) {
            const old = it.depositoryAnswers[g.group_key];
            if (g.needs_answer && (old === "add" || old === "skip")) {
              nextDepositoryAnswers[g.group_key] = old;
            }
          }
          return {
            ...it,
            preview: res,
            error: null,
            commitError: null,
            conflictResolutions: nextResolutions,
            depositoryAnswers: nextDepositoryAnswers,
          };
        })
      );
      setStepText(null);
    } finally {
      if (seq === previewSeqRef.current) setPreviewing(false);
    }
  };

  const addFiles = (incoming: FileList | File[]) => {
    const arr = Array.from(incoming);
    if (arr.length === 0) return;
    setFiles((prev) => {
      const seen = new Set(prev.map(fileId));
      const merged = [...prev];
      for (const f of arr) {
        const id = fileId(f);
        if (!seen.has(id)) {
          seen.add(id);
          merged.push(f);
        }
      }
      return merged.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    });
    setBatchItems([]);
    setExpandedIds({});
    setDiffFilter({});
    setError(null);
    setCommitResult(null);
    setAccountOverrides({});
    setStepText(null);
  };

  const removeFile = (idToRemove: string) => {
    setFiles((prev) => prev.filter((f) => fileId(f) !== idToRemove));
    setBatchItems([]);
    setExpandedIds({});
    setError(null);
    setCommitResult(null);
    setStepText(null);
  };

  const clearAllFiles = () => {
    setFiles([]);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    setBatchItems([]);
    setExpandedIds({});
    setPanMap({});
    setCustomPanAccounts({});
    setAccountOverrides({});
    setError(null);
    setCommitResult(null);
    setStepText(null);
  };

  const handlePreview = async (e: React.FormEvent) => {
    e.preventDefault();
    if (files.length === 0 || previewing || committing) return;
    setError(null);
    setCommitResult(null);
    setPreviewing(true);
    const results: BatchItem[] = [];
    const nextPanMap: Record<string, string> = {};
    const nextCustomPan: Record<string, boolean> = {};
    const nextExpanded: Record<string, boolean> = {};

    try {
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        const id = fileId(f);
        setStepText(
          files.length === 1
            ? `Reading ${f.name} & matching folios…`
            : `Previewing file ${i + 1} of ${files.length}: ${f.name}…`
        );
        try {
          const fd = new FormData();
          fd.append("file", f);
          if (password) fd.append("password", password);
          if (sourceKind) fd.append("source_kind", sourceKind);
          const res = await onPreview(fd);

          for (const acc of res.unconfirmed_accounts) {
            if (!(acc.account_key in nextPanMap)) {
              const candidate =
                acc.existing_pan || acc.detected_pan || (pans.length === 1 ? pans[0].pan : "");
              nextPanMap[acc.account_key] = candidate;
              if (candidate && !pans.some((p) => p.pan === candidate)) {
                nextCustomPan[acc.account_key] = true;
              }
            }
          }
          const initConflicts: Record<number, string> = {};
          for (const d of res.diff_events) {
            if (d.status === "conflict") {
              initConflicts[d.row_index ?? 0] = "skip";
            }
          }
          results.push({
            id,
            file: f,
            preview: res,
            error: null,
            conflictResolutions: initConflicts,
            depositoryAnswers: {},
            commitResult: null,
            commitError: null,
          });
          if (
            files.length === 1 ||
            res.conflict_count > 0 ||
            res.question_count > 0 ||
            res.warnings.length > 0
          ) {
            nextExpanded[id] = true;
          }
        } catch (err) {
          results.push({
            id,
            file: f,
            preview: null,
            error: err instanceof Error ? err.message : "Failed to parse file",
            conflictResolutions: {},
            depositoryAnswers: {},
            commitResult: null,
            commitError: null,
          });
          nextExpanded[id] = true;
        }
      }
      setBatchItems(results);
      setPanMap(nextPanMap);
      setCustomPanAccounts(nextCustomPan);
      setExpandedIds(nextExpanded);
      setAccountOverrides({});
      const ready = results.filter((r) => r.preview !== null).length;
      const failed = results.length - ready;
      setStepText(
        failed > 0
          ? `Ready to review (${ready} parsed, ${failed} failed)`
          : `Ready to review (${ready} file${ready === 1 ? "" : "s"})`
      );
    } finally {
      setPreviewing(false);
    }
  };

  const handleCommit = async () => {
    const commitTargets = batchItems.filter(
      (item) => item.preview && !item.preview.already_imported && !item.commitResult
    );
    if (commitTargets.length === 0 || committing || previewing) return;

    setError(null);
    setCommitting(true);
    let totalInserted = 0;
    let totalSkipped = 0;
    let totalSnapshots = 0;
    let totalSettled = 0;
    let committedFiles = 0;
    let failedCommits = 0;
    const updated = [...batchItems];

    try {
      for (let i = 0; i < updated.length; i++) {
        const item = updated[i];
        if (!item.preview || item.preview.already_imported || item.commitResult) {
          continue;
        }
        setStepText(
          commitTargets.length === 1
            ? `Committing ${item.file.name}…`
            : `Committing file ${committedFiles + failedCommits + 1} of ${commitTargets.length}: ${item.file.name}…`
        );
        try {
          const res = await onCommit(
            item.preview.preview_token,
            panMap,
            false,
            item.conflictResolutions,
            item.depositoryAnswers,
            accountOverrides,
            true
          );
          updated[i] = { ...item, commitResult: res, commitError: null };
          totalInserted += res.inserted_events;
          totalSkipped += res.skipped_duplicates;
          totalSnapshots += res.inserted_snapshots;
          totalSettled += (res.settled_events ?? 0) + (res.settled_stored_rows ?? 0);
          committedFiles += 1;
        } catch (err) {
          failedCommits += 1;
          updated[i] = {
            ...item,
            commitError: err instanceof Error ? err.message : "Commit failed",
          };
          setExpandedIds((prev) => ({ ...prev, [item.id]: true }));
        }
        setBatchItems([...updated]);
      }

      if (committedFiles > 0) {
        if (onBatchComplete) {
          await onBatchComplete();
        }
        setCommitResult(
          `Committed ${committedFiles} file${committedFiles === 1 ? "" : "s"}: ` +
            `${totalInserted} transaction${totalInserted === 1 ? "" : "s"} inserted, ` +
            `${totalSettled} depository row${totalSettled === 1 ? "" : "s"} settled broker trades, ` +
            `${totalSkipped} duplicates skipped, ${totalSnapshots} snapshots saved.`
        );
      }
      if (failedCommits > 0) {
        setError(
          `${failedCommits} file${failedCommits === 1 ? "" : "s"} failed to commit — see details below.`
        );
      } else {
        setFiles([]);
        if (fileInputRef.current) {
          fileInputRef.current.value = "";
        }
        setBatchItems([]);
        setExpandedIds({});
        setAccountOverrides({});
      }
      setStepText(null);
    } finally {
      setCommitting(false);
    }
  };

  const downloadCsvTemplate = () => {
    const sample = [
      "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees",
      "ZERODHA,ABCDE1234F,equity,INE040A01034,HDFCBANK,HDFC Bank Ltd,BUY,2026-04-10,10,1750.00,17500.00,18.00",
      "PPF-SBI,ABCDE1234F,ppf,,,Public Provident Fund,CONTRIBUTION,2026-04-05,1,1,150000.00,0",
    ].join("\n");
    const blob = new Blob([sample], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "chavanni_import_template.csv";
    a.click();
    URL.revokeObjectURL(url);
  };

  const mergedAccounts = (() => {
    const byKey = new Map<string, ImportPreviewResponse["unconfirmed_accounts"][number]>();
    for (const item of batchItems) {
      if (!item.preview) continue;
      for (const acc of item.preview.unconfirmed_accounts) {
        if (!byKey.has(acc.account_key)) {
          byKey.set(acc.account_key, acc);
        }
      }
    }
    return Array.from(byKey.values());
  })();

  const committableItems = batchItems.filter(
    (item) => item.preview && !item.preview.already_imported && !item.commitResult
  );
  const totalNew = batchItems.reduce((s, it) => s + (it.preview?.new_count || 0), 0);
  const totalDups = batchItems.reduce((s, it) => s + (it.preview?.duplicate_count || 0), 0);
  const totalConflicts = batchItems.reduce((s, it) => s + (it.preview?.conflict_count || 0), 0);
  const totalSettles = batchItems.reduce((s, it) => s + (it.preview?.settles_count || 0), 0);
  const totalQuestions = batchItems.reduce((s, it) => s + (it.preview?.question_count || 0), 0);
  const totalSnaps = batchItems.reduce((s, it) => s + (it.preview?.snapshot_count || 0), 0);
  // Each depository question group needs one add/skip answer before its file can be committed.
  const unansweredFor = (item: BatchItem): number =>
    item.preview
      ? (item.preview.depository_groups ?? []).filter(
          (g) => g.needs_answer && !item.depositoryAnswers[g.group_key]
        ).length
      : 0;
  const unansweredTotal = committableItems.reduce((n, it) => n + unansweredFor(it), 0);
  const failedPreviewCount = batchItems.filter((it) => it.error !== null).length;
  const totalCommitCount = committableItems.reduce((sum, item) => {
    if (!item.preview) return sum;
    const conflictCount = item.preview.diff_events.filter(
      (d) =>
        d.status === "conflict" &&
        (item.conflictResolutions[d.row_index ?? 0] || "skip") !== "skip"
    ).length;
    const addedQuestions = (item.preview.depository_groups ?? [])
      .filter((g) => g.needs_answer && item.depositoryAnswers[g.group_key] === "add")
      .reduce((n, g) => n + g.row_indices.length, 0);
    return sum + item.preview.new_count + conflictCount + addedQuestions;
  }, 0);

  const currentStep = commitResult ? 3 : batchItems.length > 0 ? 2 : 1;
  const scheduledByName = new Map(scheduledJobs.map((j) => [j.job_name, j]));
  const panIdFor = (pan: string | undefined) =>
    pans.find((p) => p.pan === pan)?.pan_id ?? "";

  const errorBanner = error ? (
    <div
      role="alert"
      className="p-3 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[13px]"
    >
      {error}
    </div>
  ) : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-[20px] font-semibold tracking-tight">Inbox &amp; Sync</h1>
        <div className="flex items-center gap-1 border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface-raised)] p-1 shadow-[var(--cv-shadow-card)]">
          {(
            [
              ["upload", "Import statement"],
              ["history", `Import history (${imports.length})`],
              ["jobs", "Auto-sync & backups"],
            ] as const
          ).map(([id, lbl]) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setError(null);
                setSubTab(id);
              }}
              className={`px-3 py-1 rounded-[6px] text-[13px] transition-colors ${
                subTab === id
                  ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                  : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>
      </div>

      {staleChips.length > 0 && (
        <div
          role="status"
          className="p-3.5 rounded-[8px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] space-y-2"
        >
          <div className="flex items-center gap-2 text-[13px] font-semibold text-[var(--cv-warning)]">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>
              {staleChips.length} source{staleChips.length === 1 ? "" : "s"} need attention
            </span>
          </div>
          <ul className="space-y-1.5 text-[12px]">
            {staleChips.map((chip) => {
              const isFeed = chip.source_kind.startsWith("sync-");
              const ageLabel = isFeed
                ? `${pricesAsOfLabel(chip.last_date)}, ${lastCheckedLabel(chip.last_checked_at).toLowerCase()}`
                : chip.age_days !== null
                  ? `${chip.age_days}d old`
                  : "never synced";
              return (
                <li
                  key={chip.source_kind}
                  className="flex flex-wrap items-center justify-between gap-2 text-[var(--cv-ink)]"
                >
                  <span>
                    <strong className="font-semibold">{chip.label}</strong> ({ageLabel}) —{" "}
                    {isFeed
                      ? "Run feed sync to fetch latest prices."
                      : "Upload an updated statement below to refresh."}
                  </span>
                  {isFeed ? (
                    <button
                      type="button"
                      disabled={runningJob !== null}
                      onClick={async () => {
                        setError(null);
                        setRunningJob(chip.source_kind);
                        try {
                          await onRunJob(chip.source_kind);
                        } catch (err) {
                          setError(
                            err instanceof Error ? err.message : `Job ${chip.source_kind} failed`
                          );
                        } finally {
                          setRunningJob(null);
                        }
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[5px] border border-[var(--cv-warning)] bg-[var(--cv-surface-raised)] text-[11px] font-semibold text-[var(--cv-ink)] hover:border-[var(--cv-accent)] disabled:opacity-50"
                    >
                      <Play className="w-3 h-3" />
                      <span>{runningJob === chip.source_kind ? "Syncing…" : "Sync now"}</span>
                    </button>
                  ) : (
                    subTab !== "upload" && (
                      <button
                        type="button"
                        onClick={() => setSubTab("upload")}
                        className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline"
                      >
                        Go to upload →
                      </button>
                    )
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {subTab === "upload" && (
        <div className="space-y-4">
          {/* 3-Step Import Progress Header */}
          <div className="cv-card px-4 py-2.5 flex flex-wrap items-center gap-3 text-[12px]">
            {(
              [
                [1, "Select files"],
                [2, "Review diff & PAN routing"],
                [3, "Commit to ledger"],
              ] as const
            ).map(([stepNum, label], idx) => {
              const active = currentStep === stepNum;
              const done = currentStep > stepNum;
              return (
                <React.Fragment key={stepNum}>
                  {idx > 0 && <span className="text-[var(--cv-rule-strong)]">→</span>}
                  <div
                    className={`inline-flex items-center gap-1.5 ${
                      active
                        ? "font-semibold text-[var(--cv-accent)]"
                        : done
                        ? "text-[var(--cv-gain)] font-semibold"
                        : "text-[var(--cv-ink-muted)]"
                    }`}
                  >
                    <span
                      className={`w-5 h-5 rounded-full inline-flex items-center justify-center text-[11px] font-semibold ${
                        active
                          ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)]"
                          : done
                          ? "bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] border border-[var(--cv-gain)]/40"
                          : "bg-[var(--cv-surface-sunken)] text-[var(--cv-ink-muted)]"
                      }`}
                    >
                      {done ? "✓" : stepNum}
                    </span>
                    <span>{label}</span>
                  </div>
                </React.Fragment>
              );
            })}
          </div>

          <form onSubmit={handlePreview} className="cv-card p-5 space-y-4">
            <div className="text-[13px] text-[var(--cv-ink-muted)] leading-relaxed">
              Drop one or multiple statements (e.g. yearly Zerodha Console CSV/XLSX exports,
              CAMS/KFintech CAS PDFs, CDSL Easi DPC9/CSV, or Chavanni CSV). Preview computes{" "}
              <span className="font-semibold text-[var(--cv-gain)]">+ New</span>,{" "}
              <span className="font-semibold text-[var(--cv-accent)]">≈ Settles broker trades</span>,{" "}
              <span className="font-semibold text-[var(--cv-warning)]">? Needs answer</span>,{" "}
              <span className="font-semibold">= Duplicate</span>, and{" "}
              <span className="font-semibold text-[var(--cv-warning)]">! Conflict</span> before
              writing anything to your ledger.
            </div>

            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragActive(false);
                if (e.dataTransfer.files?.length) {
                  addFiles(e.dataTransfer.files);
                }
              }}
              onClick={() => fileInputRef.current?.click()}
              className={`p-6 rounded-[8px] border border-dashed cursor-pointer text-center transition-colors ${
                dragActive
                  ? "border-[var(--cv-accent)] bg-[var(--cv-accent-soft)]"
                  : "border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] hover:border-[var(--cv-accent)]"
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".pdf,.csv,.xlsx,.dpc9,.txt"
                onChange={(e) => {
                  if (e.target.files?.length) addFiles(e.target.files);
                  e.target.value = "";
                }}
                className="hidden"
              />
              <Upload className="w-5 h-5 mx-auto mb-2 text-[var(--cv-accent)]" />
              {files.length > 0 ? (
                <div className="text-[13px]">
                  <span className="font-semibold text-[var(--cv-ink)]">
                    {files.length} file{files.length === 1 ? "" : "s"} queued
                  </span>{" "}
                  <span className="text-[var(--cv-ink-muted)]">— click or drop to add more</span>
                </div>
              ) : (
                <div className="text-[13px] text-[var(--cv-ink-muted)] space-y-1">
                  <div className="font-semibold text-[var(--cv-accent)]">
                    Drop statement files here or click to browse (single or multiple)
                  </div>
                  <div className="text-[11px]">
                    Supports: CAMS / KFintech MF CAS PDF · NSDL / CDSL Demat CAS PDF · Zerodha
                    Console CSV / XLSX · CDSL Easi DPC9 / CSV · Chavanni CSV
                  </div>
                </div>
              )}
            </div>

            {files.length > 0 && (
              <div className="border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-2.5 space-y-2">
                <div className="flex items-center justify-between text-[11px] text-[var(--cv-ink-muted)] px-1">
                  <span>Queued files ({files.length}, sorted by filename)</span>
                  <button
                    type="button"
                    onClick={clearAllFiles}
                    className="text-[var(--cv-loss)] font-semibold hover:underline"
                  >
                    Clear all
                  </button>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {files.map((f) => {
                    const id = fileId(f);
                    return (
                      <span
                        key={id}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[12px]"
                      >
                        <span className="font-semibold max-w-[220px] truncate">{f.name}</span>
                        <span className="text-[11px] text-[var(--cv-ink-muted)]">
                          ({(f.size / 1024).toFixed(1)} KB)
                        </span>
                        <button
                          type="button"
                          aria-label={`Remove ${f.name}`}
                          onClick={() => removeFile(id)}
                          className="text-[var(--cv-ink-muted)] hover:text-[var(--cv-loss)]"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </span>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-end">
              <label className="block">
                <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                  CAS PDF password (if any)
                </span>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Leave blank to try saved CAS passwords from Settings"
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
                />
              </label>

              <label className="block">
                <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                  Format override
                </span>
                <select
                  value={sourceKind}
                  onChange={(e) => setSourceKind(e.target.value)}
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
                >
                  <option value="">Auto-detect</option>
                  <option value="cas">CAS PDF (CAMS / KFintech / NSDL / CDSL)</option>
                  <option value="zerodha_tradebook">Zerodha Tradebook CSV</option>
                  <option value="zerodha_xlsx">Zerodha Tradebook XLSX</option>
                  <option value="cdsl_dpc9">CDSL Easi DPC9 (~-delimited)</option>
                  <option value="cdsl_csv">CDSL Easi Transaction-cum-Holding CSV</option>
                  <option value="chavanni_csv">Chavanni Universal CSV</option>
                </select>
              </label>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <button
                type="submit"
                disabled={files.length === 0 || previewing || committing}
                className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-[6px] text-[13px] font-semibold disabled:opacity-45 transition-colors ${
                  files.length > 0 && batchItems.length === 0
                    ? "bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)]"
                    : "border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[var(--cv-ink)] hover:border-[var(--cv-accent)]"
                }`}
              >
                <Upload className="w-3.5 h-3.5" />
                <span>
                  {previewing
                    ? "Previewing…"
                    : files.length > 1
                    ? `Preview ${files.length} files`
                    : "Preview diff"}
                </span>
              </button>
              <button
                type="button"
                onClick={downloadCsvTemplate}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Download CSV template</span>
              </button>
              {stepText && (
                <span className="text-[12px] text-[var(--cv-ink-muted)]">{stepText}</span>
              )}
            </div>
          </form>

          {/* Collapsible Statement Export Guide */}
          <div className="cv-card overflow-hidden">
            <button
              type="button"
              onClick={() => setGuideOpen((v) => !v)}
              className="w-full px-4 py-3 flex items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)] transition-colors"
            >
              <span className="inline-flex items-center gap-2 text-[13px] font-semibold">
                <BookOpen className="w-4 h-4 text-[var(--cv-accent)]" />
                <span>How to export statements from CAMS, Zerodha &amp; CDSL</span>
              </span>
              {guideOpen ? (
                <ChevronDown className="w-4 h-4 text-[var(--cv-ink-muted)]" />
              ) : (
                <ChevronRight className="w-4 h-4 text-[var(--cv-ink-muted)]" />
              )}
            </button>
            {guideOpen && (
              <div className="px-4 pb-4 pt-2 border-t border-[var(--cv-rule)] grid grid-cols-1 md:grid-cols-2 gap-3 text-[12px]">
                <div className="p-3 rounded-[6px] bg-[var(--cv-surface)] border border-[var(--cv-rule)] space-y-1">
                  <div className="font-semibold text-[var(--cv-ink)]">
                    CAMS / KFintech / MFCentral (Mutual Funds)
                  </div>
                  <p className="text-[var(--cv-ink-muted)] leading-relaxed">
                    Request a <strong>Detailed CAS PDF</strong> (not Summary) covering your full
                    transaction history since inception. Save your PDF password in Settings →
                    Security &amp; Secrets for automatic unlocking.
                  </p>
                </div>
                <div className="p-3 rounded-[6px] bg-[var(--cv-surface)] border border-[var(--cv-rule)] space-y-1">
                  <div className="font-semibold text-[var(--cv-ink)]">
                    Zerodha Console (Stocks &amp; ETFs)
                  </div>
                  <p className="text-[var(--cv-ink-muted)] leading-relaxed">
                    Go to <strong>Console → Reports → Tradebook</strong>, select Segment: Equity,
                    and export XLSX or CSV. You can drop multiple financial-year files at once —
                    Chavanni sorts and deduplicates automatically.
                  </p>
                </div>
                <div className="p-3 rounded-[6px] bg-[var(--cv-surface)] border border-[var(--cv-rule)] space-y-1">
                  <div className="font-semibold text-[var(--cv-ink)]">
                    NSDL / CDSL Demat CAS &amp; CDSL Easi
                  </div>
                  <p className="text-[var(--cv-ink-muted)] leading-relaxed">
                    Drop your monthly NSDL/CDSL consolidated demat CAS PDF or CDSL Easi{" "}
                    <span className="font-mono-code">DPC9</span> / Transaction-cum-Holding CSV to
                    record closing balances for statement reconciliation. Credits and debits that
                    match your broker&apos;s trades settle them instead of adding units; anything
                    else is asked about before commit.
                  </p>
                </div>
                <div className="p-3 rounded-[6px] bg-[var(--cv-surface)] border border-[var(--cv-rule)] space-y-1">
                  <div className="font-semibold text-[var(--cv-ink)]">
                    EPF, PPF &amp; Other Brokers
                  </div>
                  <p className="text-[var(--cv-ink-muted)] leading-relaxed">
                    Use the <strong>Chavanni CSV template</strong> above for bulk imports, or add
                    contributions and interest payouts directly from Holdings → Add transaction.
                  </p>
                </div>
              </div>
            )}
          </div>

          {errorBanner}

          {commitResult && (
            <div className="p-3 rounded-[6px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] text-[13px] font-semibold">
              {commitResult}
            </div>
          )}

          {batchItems.length > 0 && (
            <div className="cv-card p-4 sm:p-5 space-y-4 border-[var(--cv-rule-strong)]">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-[var(--cv-rule)]">
                <div>
                  <h2 className="text-[16px] font-semibold">
                    {batchItems.length === 1
                      ? `Diff preview: ${batchItems[0].file.name}`
                      : `Batch diff preview: ${batchItems.length} files`}
                  </h2>
                  <p className="text-[12px] text-[var(--cv-ink-muted)]">
                    <span className="text-[var(--cv-gain)] font-semibold">+{totalNew} new</span>,{" "}
                    {totalSettles > 0 && (
                      <>
                        <span className="text-[var(--cv-accent)] font-semibold">
                          ≈ {totalSettles} settle broker trades
                        </span>
                        ,{" "}
                      </>
                    )}
                    {totalQuestions > 0 && (
                      <>
                        <span className="text-[var(--cv-warning)] font-semibold">
                          ? {totalQuestions} need an answer
                        </span>
                        ,{" "}
                      </>
                    )}
                    <span>= {totalDups} duplicate</span>,{" "}
                    <span className={totalConflicts > 0 ? "text-[var(--cv-warning)] font-semibold" : ""}>
                      ! {totalConflicts} conflict
                    </span>
                    , {totalSnaps} closing snapshots
                    {failedPreviewCount > 0 ? ` · ${failedPreviewCount} failed to parse` : ""}
                  </p>
                </div>

                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    disabled={
                      committableItems.length === 0 || committing || previewing || unansweredTotal > 0
                    }
                    onClick={handleCommit}
                    className="px-4 py-2 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold disabled:opacity-50 transition-colors"
                  >
                    {committableItems.length === 0
                      ? batchItems.some((it) => it.preview?.already_imported)
                        ? "Already imported (idempotent)"
                        : "Nothing to commit"
                      : unansweredTotal > 0
                      ? `Answer ${unansweredTotal} question${unansweredTotal === 1 ? "" : "s"} first`
                      : committing
                      ? "Committing…"
                      : committableItems.length > 1
                      ? `Commit ${committableItems.length} files (${totalCommitCount} txns)`
                      : `Commit ${totalCommitCount} transaction${totalCommitCount === 1 ? "" : "s"}`}
                  </button>
                </div>
              </div>

              {mergedAccounts.length > 0 && (
                <div className="space-y-2">
                  <h3 className="text-[13px] font-semibold">Account PAN routing</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {mergedAccounts.map((acc) => {
                      const isCustom = !!customPanAccounts[acc.account_key] || pans.length === 0;
                      return (
                        <div
                          key={acc.account_key}
                          className="p-3 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] space-y-2"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="min-w-0">
                              <div className="text-[13px] font-semibold truncate">
                                {acc.institution} · {acc.external_id}
                              </div>
                              <div className="text-[11px] text-[var(--cv-ink-muted)]">
                                {acc.is_secondary_joint_copy
                                  ? "Secondary joint copy (skipped)"
                                  : acc.needs_confirmation
                                  ? "Confirm PAN before commit"
                                  : "Matched existing PAN"}
                              </div>
                            </div>
                            {!isCustom ? (
                              <select
                                aria-label={`PAN for ${acc.institution} ${acc.external_id}`}
                                value={panIdFor(panMap[acc.account_key] || "")}
                                onChange={(e) => {
                                  if (e.target.value === "__custom__") {
                                    setCustomPanAccounts((p) => ({
                                      ...p,
                                      [acc.account_key]: true,
                                    }));
                                    const nextMap = { ...panMap, [acc.account_key]: "" };
                                    setPanMap(nextMap);
                                    void repreviewWithPanMap(nextMap);
                                  } else {
                                    const chosen = pans.find(
                                      (p) => p.pan_id === e.target.value
                                    );
                                    const nextMap = {
                                      ...panMap,
                                      [acc.account_key]: chosen?.pan ?? "",
                                    };
                                    setPanMap(nextMap);
                                    void repreviewWithPanMap(nextMap);
                                  }
                                }}
                                className="max-w-[165px] px-2 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] font-mono-code text-[12px]"
                              >
                                <option value="">Select PAN…</option>
                                {pans.map((p) => (
                                  <option key={p.pan_id} value={p.pan_id}>
                                    {panOptionLabel(p)}
                                  </option>
                                ))}
                                <option value="__custom__">Other PAN…</option>
                              </select>
                            ) : (
                              <div className="flex items-center gap-1">
                                <input
                                  type={
                                    !privacy && revealedPanInputs[acc.account_key]
                                      ? "text"
                                      : "password"
                                  }
                                  aria-label={`PAN for ${acc.institution} ${acc.external_id}`}
                                  autoComplete="off"
                                  value={panMap[acc.account_key] || ""}
                                  onChange={(e) =>
                                    setPanMap({
                                      ...panMap,
                                      [acc.account_key]: e.target.value.toUpperCase(),
                                    })
                                  }
                                  onBlur={() => void repreviewWithPanMap(panMap)}
                                  placeholder="ABCDE1234F"
                                  className="w-28 px-2 py-1 rounded-[5px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] font-mono-code text-[12px]"
                                />
                                {(privacy || !revealedPanInputs[acc.account_key]) &&
                                  (panMap[acc.account_key] || "").length >= 4 && (
                                    <span
                                      className="font-mono-code text-[11px] text-[var(--cv-ink-muted)]"
                                      aria-label="PAN hidden"
                                    >
                                      {maskPan(panMap[acc.account_key])}
                                    </span>
                                  )}
                                {!privacy && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setRevealedPanInputs((r) => ({
                                        ...r,
                                        [acc.account_key]: !r[acc.account_key],
                                      }))
                                    }
                                    className="inline-flex items-center justify-center w-5 h-5 rounded-[4px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] hover:bg-[var(--cv-surface-sunken)]"
                                    aria-label={
                                      revealedPanInputs[acc.account_key] ? "Hide PAN" : "Reveal PAN"
                                    }
                                    aria-pressed={!!revealedPanInputs[acc.account_key]}
                                    title={revealedPanInputs[acc.account_key] ? "Hide PAN" : "Reveal PAN"}
                                  >
                                    {revealedPanInputs[acc.account_key] ? (
                                      <EyeOff size={12} aria-hidden />
                                    ) : (
                                      <Eye size={12} aria-hidden />
                                    )}
                                  </button>
                                )}
                                {pans.length > 0 && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setCustomPanAccounts((p) => ({
                                        ...p,
                                        [acc.account_key]: false,
                                      }))
                                    }
                                    className="text-[11px] text-[var(--cv-accent)] hover:underline"
                                  >
                                    List
                                  </button>
                                )}
                              </div>
                            )}
                          </div>

                          {!acc.is_secondary_joint_copy && accounts.length > 0 && (
                            <label className="flex items-center justify-between gap-2 text-[11px] text-[var(--cv-ink-muted)]">
                              <span>Link to existing account</span>
                              <select
                                value={accountOverrides[acc.account_key] ?? ""}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  if (!val) {
                                    const next = { ...accountOverrides };
                                    delete next[acc.account_key];
                                    setAccountOverrides(next);
                                    return;
                                  }
                                  const id = Number(val);
                                  setAccountOverrides({
                                    ...accountOverrides,
                                    [acc.account_key]: id,
                                  });
                                  const matched = accounts.find((a) => a.id === id);
                                  if (matched?.owner_pan) {
                                    const nextMap = {
                                      ...panMap,
                                      [acc.account_key]: matched.owner_pan,
                                    };
                                    setPanMap(nextMap);
                                    void repreviewWithPanMap(nextMap);
                                  }
                                }}
                                className="max-w-[210px] px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[11px] text-[var(--cv-ink)]"
                              >
                                <option value="">Auto (create or match)</option>
                                {accounts.map((a) => (
                                  <option key={a.id} value={a.id}>
                                    {a.institution} · {a.external_id} (
                                    {a.owner_pan ? maskPan(a.owner_pan) : "No PAN"})
                                  </option>
                                ))}
                              </select>
                            </label>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              <div className="space-y-3">
                {batchItems.map((item) => {
                  const isOpen = !!expandedIds[item.id];
                  const prev = item.preview;
                  const activeDiffFilter = diffFilter[item.id] || "all";
                  const visibleDiffs = prev
                    ? prev.diff_events.filter((d) => {
                        const alreadyCounted =
                          d.event_type === "OPENING_LOT" &&
                          d.statement_units != null &&
                          Number(d.quantity) === 0;
                        if (activeDiffFilter === "all") return true;
                        if (activeDiffFilter === "already_counted") return alreadyCounted;
                        if (activeDiffFilter === "new") return d.status === "new" && !alreadyCounted;
                        return d.status === activeDiffFilter;
                      })
                    : [];
                  return (
                    <div
                      key={item.id}
                      className="border border-[var(--cv-rule)] rounded-[8px] bg-[var(--cv-surface)] overflow-hidden"
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedIds((p) => ({ ...p, [item.id]: !p[item.id] }))
                        }
                        className="w-full px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-[var(--cv-surface-sunken)]"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {isOpen ? (
                            <ChevronDown className="w-4 h-4 shrink-0 text-[var(--cv-ink-muted)]" />
                          ) : (
                            <ChevronRight className="w-4 h-4 shrink-0 text-[var(--cv-ink-muted)]" />
                          )}
                          <span className="font-semibold text-[13px] truncate">
                            {item.file.name}
                          </span>
                          {prev && (
                            <span className="text-[11px] text-[var(--cv-ink-muted)]">
                              {prev.source_kind} · +{prev.new_count} new
                              {prev.settles_count > 0 ? `, ≈ ${prev.settles_count} settle trades` : ""}
                              {prev.question_count > 0 ? `, ? ${prev.question_count} to answer` : ""}, ={" "}
                              {prev.duplicate_count} dup, ! {prev.conflict_count} conflict
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-2 text-[11px] shrink-0">
                          {item.error && (
                            <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] font-semibold">
                              Parse error
                            </span>
                          )}
                          {item.commitError && (
                            <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] font-semibold">
                              Commit error
                            </span>
                          )}
                          {item.commitResult && (
                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)] font-semibold">
                              <CheckCircle2 className="w-3 h-3" />
                              Committed +{item.commitResult.inserted_events}
                              {(item.commitResult.settled_events ?? 0) +
                                (item.commitResult.settled_stored_rows ?? 0) >
                              0
                                ? ` · settled ${(item.commitResult.settled_events ?? 0) + (item.commitResult.settled_stored_rows ?? 0)}`
                                : ""}
                            </span>
                          )}
                          {prev?.already_imported && (
                            <span className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[var(--cv-ink-muted)]">
                              Already imported
                            </span>
                          )}
                        </div>
                      </button>

                      {isOpen && (
                        <div className="p-3.5 pt-3 border-t border-[var(--cv-rule)] space-y-3 bg-[var(--cv-surface-raised)]">
                          {item.error && (
                            <div className="p-2.5 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]">
                              {item.error}
                            </div>
                          )}
                          {item.commitError && (
                            <div className="p-2.5 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]">
                              {item.commitError}
                            </div>
                          )}
                          {prev && prev.warnings.length > 0 && (
                            <div className="p-2.5 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[12px] space-y-1">
                              <div className="font-semibold flex items-center gap-1.5">
                                <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                                <span>
                                  Parser &amp; reconciliation notices ({prev.warnings.length})
                                </span>
                              </div>
                              <ul className="list-disc pl-5 space-y-0.5">
                                {prev.warnings.map((w, wi) => (
                                  <li key={wi}>{w}</li>
                                ))}
                              </ul>
                            </div>
                          )}

                          {prev && (
                            <div className="space-y-2">
                              <div className="flex max-w-full flex-wrap items-center gap-0.5 border border-[var(--cv-rule)] rounded-[6px] bg-[var(--cv-surface)] p-0.5 text-[11px]">
                                {(
                                  [
                                    ["all", `All (${prev.diff_events.length})`],
                                    ["new", `+ New (${prev.new_count})`],
                                    ...(prev.diff_events.some(
                                      (d) =>
                                        d.event_type === "OPENING_LOT" &&
                                        d.statement_units != null &&
                                        Number(d.quantity) === 0
                                    )
                                      ? ([
                                          [
                                            "already_counted",
                                            `Already counted (${prev.diff_events.filter(
                                              (d) =>
                                                d.event_type === "OPENING_LOT" &&
                                                d.statement_units != null &&
                                                Number(d.quantity) === 0
                                            ).length})`,
                                          ],
                                        ] as const)
                                      : []),
                                    ...(prev.settles_count > 0
                                      ? ([["settles", `≈ Settles (${prev.settles_count})`]] as const)
                                      : []),
                                    ...(prev.question_count > 0
                                      ? ([["question", `? Questions (${prev.question_count})`]] as const)
                                      : []),
                                    ["conflict", `! Conflicts (${prev.conflict_count})`],
                                    ["duplicate", `= Duplicates (${prev.duplicate_count})`],
                                  ] as const
                                ).map(([fid, flbl]) => (
                                  <button
                                    key={fid}
                                    type="button"
                                    onClick={() =>
                                      setDiffFilter((p) => ({ ...p, [item.id]: fid }))
                                    }
                                    className={`whitespace-nowrap px-2 py-0.5 rounded-[4px] ${
                                      activeDiffFilter === fid
                                        ? "bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold"
                                        : "text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                                    }`}
                                  >
                                    {flbl}
                                  </button>
                                ))}
                              </div>

                              {(prev.depository_groups ?? []).map((g) => (
                                <div
                                  key={g.group_key}
                                  className="p-2.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[12px] space-y-1.5"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div>
                                      <span className="font-semibold">{g.instrument_name}</span>
                                      {g.pan && (
                                        <span className="ml-1.5 font-mono-code text-[11px] text-[var(--cv-ink-muted)]">
                                          {maskPan(g.pan)}
                                        </span>
                                      )}
                                    </div>
                                    <div className="text-[11px] text-[var(--cv-ink-muted)]">
                                      Add: {Number(g.add_units) > 0 ? "+" : ""}
                                      {g.add_units} units · Skip: {Number(g.skip_units) > 0 ? "+" : ""}
                                      {g.skip_units} units
                                    </div>
                                  </div>
                                  {g.needs_answer ? (
                                    <>
                                      <div className="text-[var(--cv-warning)]">{g.reason}</div>
                                      <select
                                        aria-label={`Depository answer for ${g.instrument_name} ${g.pan ? maskPan(g.pan) : ""}`}
                                        value={item.depositoryAnswers[g.group_key] || ""}
                                        onChange={(e) => {
                                          const val = e.target.value;
                                          setBatchItems((cur) =>
                                            cur.map((it) =>
                                              it.id === item.id
                                                ? {
                                                    ...it,
                                                    depositoryAnswers: {
                                                      ...it.depositoryAnswers,
                                                      [g.group_key]: val,
                                                    },
                                                  }
                                                : it
                                            )
                                          );
                                        }}
                                        className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)] bg-[var(--cv-surface-raised)] text-[11px] text-[var(--cv-ink)]"
                                      >
                                        <option value="">Choose…</option>
                                        <option value="add">
                                          {g.question_kind === "bonus"
                                            ? "Add as bonus (cost ₹0)"
                                            : g.question_kind === "credit"
                                            ? "Add as transfer in (cost unknown)"
                                            : g.question_kind === "market_sale"
                                            ? "Add as a sale (price unknown)"
                                            : "Add as transfer out"}
                                        </option>
                                        <option value="skip">
                                          {g.question_kind === "credit" || g.question_kind === "bonus"
                                            ? "Skip (already counted)"
                                            : "Skip (leave the units)"}
                                        </option>
                                      </select>
                                    </>
                                  ) : (
                                    <div className="text-[var(--cv-ink-muted)]">
                                      {g.reason
                                        ? g.reason
                                        : g.has_broker_trades
                                        ? "No question: these rows settle broker trades."
                                        : "No question: no broker trades exist for this holding, so these rows are recorded as new."}
                                    </div>
                                  )}
                                </div>
                              ))}

                              {(prev.settled_depository ?? []).length > 0 && (
                                <div className="p-2.5 rounded-[6px] border border-[var(--cv-accent)] bg-[var(--cv-accent-soft)] text-[12px] space-y-1">
                                  <div className="font-semibold text-[var(--cv-accent)]">
                                    Settles {(prev.settled_depository ?? []).length} depository row
                                    {(prev.settled_depository ?? []).length === 1 ? "" : "s"} already in your
                                    ledger
                                  </div>
                                  <p className="text-[var(--cv-ink-muted)]">
                                    These trades are the shares your depository statement credited or
                                    debited. The units stay counted once, with the cost and date from
                                    these trades. Undoing this import brings the depository rows back.
                                  </p>
                                  <ul className="space-y-0.5">
                                    {(prev.settled_depository ?? []).map((r) => (
                                      <li key={r.event_id}>
                                        <span className="font-mono-code">#{r.event_id}</span>{" "}
                                        {r.event_type === "TRANSFER_IN" ? "credit" : "debit"} of{" "}
                                        {Number(r.quantity).toFixed(4)} on {r.trade_date} ·{" "}
                                        {r.account_label}
                                        {Number(r.remainder) > 0
                                          ? ` · ${Number(r.remainder).toFixed(4)} units stay unsettled`
                                          : ""}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto max-h-[340px]">
                                <table className="cv-ledger-table">
                                  <thead>
                                    <tr>
                                      <th>Diff</th>
                                      <th>Date</th>
                                      <th>Type</th>
                                      <th>Instrument</th>
                                      <th>Account</th>
                                      <th className="num">Units</th>
                                      <th className="num">Amount</th>
                                      <th>Reason / Action</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {visibleDiffs.map((d, idx) => {
                                      const rowIdx = d.row_index ?? idx;
                                      const alreadyCounted =
                                        d.event_type === "OPENING_LOT" &&
                                        d.statement_units != null &&
                                        Number(d.quantity) === 0;
                                      return (
                                        <tr key={rowIdx}>
                                          <td>
                                            <span
                                              className={`px-1.5 py-0.5 text-[11px] rounded-[4px] border font-semibold whitespace-nowrap ${
                                                alreadyCounted
                                                  ? "border-[var(--cv-rule-strong)] bg-[var(--cv-surface-sunken)] text-[var(--cv-ink-muted)]"
                                                  : d.status === "new"
                                                  ? "border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                                                  : d.status === "settles"
                                                  ? "border-[var(--cv-accent)] bg-[var(--cv-accent-soft)] text-[var(--cv-accent)]"
                                                  : d.status === "conflict" || d.status === "question"
                                                  ? "border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[var(--cv-warning)]"
                                                  : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]"
                                              }`}
                                            >
                                              {alreadyCounted
                                                ? "Already counted"
                                                : d.status === "new"
                                                ? "+ New"
                                                : d.status === "settles"
                                                ? "≈ Settles trades"
                                                : d.status === "question"
                                                ? "? Needs answer"
                                                : d.status === "conflict"
                                                ? "! Conflict"
                                                : "= Duplicate"}
                                            </span>
                                          </td>
                                          <td className="font-mono-code text-[12px] whitespace-nowrap">
                                            {d.trade_date}
                                          </td>
                                          <td>{d.event_type}</td>
                                          <td className="font-semibold">{d.instrument_name}</td>
                                          <td className="text-[12px] text-[var(--cv-ink-muted)]">
                                            {d.account_label}
                                          </td>
                                          <td className="num">{Number(d.quantity).toFixed(4)}</td>
                                          <td className="num">
                                            {alreadyCounted ? (
                                              <span className="text-[var(--cv-ink-muted)]">—</span>
                                            ) : (
                                              <Money value={d.amount} privacy={privacy} decimals={2} />
                                            )}
                                          </td>
                                          <td className="text-[12px] text-[var(--cv-ink-muted)]">
                                            <div>{d.reason}</div>
                                            {d.status === "conflict" && (
                                              <select
                                                aria-label={`Conflict resolution for row ${rowIdx}`}
                                                value={item.conflictResolutions[rowIdx] || "skip"}
                                                onChange={(e) => {
                                                  const val = e.target.value;
                                                  setBatchItems((cur) =>
                                                    cur.map((it) =>
                                                      it.id === item.id
                                                        ? {
                                                            ...it,
                                                            conflictResolutions: {
                                                              ...it.conflictResolutions,
                                                              [rowIdx]: val,
                                                            },
                                                          }
                                                        : it
                                                    )
                                                  );
                                                }}
                                                className="mt-1 px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-warning)] bg-[var(--cv-surface)] text-[11px] text-[var(--cv-ink)]"
                                              >
                                                <option value="skip">Skip (keep existing)</option>
                                                <option value="keep_both">Keep both</option>
                                                {d.conflicting_event_id !== null &&
                                                  d.conflicting_event_id !== undefined && (
                                                    <option value="replace_existing">
                                                      Replace existing (#{d.conflicting_event_id})
                                                    </option>
                                                  )}
                                              </select>
                                            )}

                                          </td>
                                        </tr>
                                      );
                                    })}
                                  </tbody>
                                </table>
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {subTab === "history" && (
        <div className="space-y-3">
          {errorBanner}
          {undoDecisions.length > 0 && (
            <div
              role="status"
              className="p-3 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[13px] space-y-2"
            >
              <p className="font-semibold">
                The import was undone. {undoDecisions.length === 1 ? "One thing was" : `${undoDecisions.length} things were`}{" "}
                decided for you, because nobody was asked about {undoDecisions.length === 1 ? "it" : "them"}:
              </p>
              <ul className="space-y-2">
                {undoDecisions.map((d, i) => (
                  <li key={`${d.import_file_id}-${i}`} className="break-words">
                    <span>{d.what_was_done}</span>{" "}
                    <span className="text-[var(--cv-ink-muted)]">{d.if_wrong}</span>
                  </li>
                ))}
              </ul>
              <button
                type="button"
                onClick={() => setUndoDecisions([])}
                className="px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[12px]"
              >
                Dismiss
              </button>
            </div>
          )}
          <div className="cv-card overflow-x-auto">
            <table className="cv-ledger-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Filename</th>
                  <th>Source</th>
                  <th>Imported at</th>
                  <th className="num">Events</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {imports.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="text-center py-6 text-[var(--cv-ink-muted)]">
                      No statements imported yet. Drop a CAS PDF or Zerodha tradebook above.
                    </td>
                  </tr>
                ) : (
                  imports.map((imp) => (
                    <tr key={imp.id}>
                      <td className="font-mono-code">#{imp.id}</td>
                      <td className="font-semibold">{imp.filename}</td>
                      <td>{imp.source_kind}</td>
                      <td className="font-mono-code text-[12px]">
                        {formatIst(imp.imported_at)}
                      </td>
                      <td className="num">{imp.event_count}</td>
                      <td>
                        <span
                          className={`px-1.5 py-0.5 text-[11px] rounded-[4px] border font-semibold ${
                            imp.status === "committed"
                              ? "border-[var(--cv-gain)]/40 bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                              : "border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[var(--cv-ink-muted)]"
                          }`}
                        >
                          {imp.status}
                        </span>
                      </td>
                      <td>
                        {imp.status === "committed" &&
                          (confirmReverseId === imp.id ? (
                            <span className="inline-flex items-center gap-1.5 text-[11px]">
                              <button
                                type="button"
                                onClick={async () => {
                                  setError(null);
                                  setUndoDecisions([]);
                                  try {
                                    setUndoDecisions(await onReverseImport(imp.id));
                                  } catch (err) {
                                    setError(
                                      err instanceof Error ? err.message : "Failed to reverse import"
                                    );
                                  } finally {
                                    setConfirmReverseId(null);
                                  }
                                }}
                                className="px-2 py-0.5 rounded-[4px] bg-[var(--cv-loss)] text-[var(--cv-loss-ink)] font-semibold"
                              >
                                Reverse import
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmReverseId(null)}
                                className="px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)]"
                              >
                                Cancel
                              </button>
                            </span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => setConfirmReverseId(imp.id)}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[4px] border border-[var(--cv-rule)] text-[12px] hover:border-[var(--cv-loss)] hover:text-[var(--cv-loss)]"
                            >
                              <RotateCcw className="w-3 h-3" />
                              <span>Reverse</span>
                            </button>
                          ))}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {subTab === "jobs" && (
        <div className="space-y-4">
          {errorBanner}
          <div className="cv-card p-3 flex flex-wrap items-center justify-between gap-2 text-[12px] text-[var(--cv-ink-muted)]">
            <span>
              Want to pause or customize recurring schedules? Configure cron timers live without
              restarting.
            </span>
            {onNavigateSettings && (
              <button
                type="button"
                onClick={onNavigateSettings}
                className="font-semibold text-[var(--cv-accent)] hover:underline"
              >
                Configure schedules in Settings →
              </button>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {JOB_LIST.map((j) => {
              const sched = scheduledByName.get(j.name);
              const schedule = j.onDemand
                ? "On demand"
                : sched
                ? jobScheduleText(sched.enabled, sched.cron)
                : "Schedule unavailable";
              return (
                <div
                  key={j.name}
                  className="cv-card p-4 flex flex-col justify-between gap-3"
                >
                  <div>
                    <div className="font-semibold text-[13.5px]">{j.label}</div>
                    <div className="text-[12px] text-[var(--cv-ink-muted)] mt-0.5">
                      Schedule: {schedule} · Zero API cost
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={runningJob !== null}
                    onClick={async () => {
                      setError(null);
                      setRunningJob(j.name);
                      try {
                        await onRunJob(j.name);
                      } catch (err) {
                        setError(err instanceof Error ? err.message : `Job ${j.name} failed`);
                      } finally {
                        setRunningJob(null);
                      }
                    }}
                    className="self-start inline-flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[12px] font-semibold hover:border-[var(--cv-accent)] disabled:opacity-50"
                  >
                    <Play className="w-3 h-3" />
                    <span>{runningJob === j.name ? "Running…" : "Run now"}</span>
                  </button>
                </div>
              );
            })}
          </div>

          <section className="space-y-2">
            <h2 className="text-[15px] font-semibold">Recent job runs</h2>
            <div className="cv-card overflow-x-auto">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Status</th>
                    <th>Started</th>
                    <th>Summary / Error</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((r) => (
                    <tr key={r.id}>
                      <td className="font-mono-code font-semibold">{r.job_name}</td>
                      <td>
                        <span
                          className={`px-1.5 py-0.5 text-[11px] font-semibold rounded-[4px] border ${
                            r.status === "ok"
                              ? "border-[var(--cv-gain)] bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                              : r.status === "failed"
                              ? "border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)]"
                              : "border-[var(--cv-rule)]"
                          }`}
                        >
                          {r.status}
                        </span>
                      </td>
                      <td className="font-mono-code text-[12px] whitespace-nowrap">
                        {formatIst(r.started_at, { seconds: true })}
                      </td>
                      <td className="font-mono-code text-[11px] text-[var(--cv-ink-muted)] max-w-[360px] truncate">
                        {r.error || r.summary}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </div>
  );
};
