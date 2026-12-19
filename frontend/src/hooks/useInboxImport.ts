import React, { useRef, useState } from "react";
import {
  fileId,
  type BatchItem,
  type DiffFilter,
  type ImportPreviewResponse,
  type InboxPageProps,
  type UndoDecisionDto,
} from "../lib/inbox";

export function useInboxImport({
  onPreview,
  onCommit,
  onBatchComplete,
  pans,
}: Pick<InboxPageProps, "onPreview" | "onCommit" | "onBatchComplete" | "pans">) {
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
      "account,pan,kind,isin,ticker,name,event_type,trade_date,quantity,price,amount,fees,scheme_code,pension_fund_manager,asset_class,nps_tier,employee_amount,employer_amount,voluntary_amount",
      "ZERODHA,ABCDE1234F,equity,INE040A01034,HDFCBANK,HDFC Bank Ltd,BUY,2026-04-10,10,1750.00,17500.00,18.00,,,,,,,",
      "PPF-SBI,ABCDE1234F,ppf,,,Public Provident Fund,CONTRIBUTION,2026-04-05,1,1,150000.00,0,,,,,,,",
      "110000000041,ABCDE1234F,nps,,SM001003,SBI NPS Scheme E Tier I,BUY,2026-04-10,10,20.00,200.00,0,SM001003,SBI Pension Funds,E,I,120,60,20",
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
  const panIdFor = (pan: string | undefined) =>
    pans.find((p) => p.pan === pan)?.pan_id ?? "";

  return {
    files,
    setFiles,
    dragActive,
    setDragActive,
    fileInputRef,
    password,
    setPassword,
    sourceKind,
    setSourceKind,
    stepText,
    batchItems,
    setBatchItems,
    expandedIds,
    setExpandedIds,
    diffFilter,
    setDiffFilter,
    panMap,
    setPanMap,
    customPanAccounts,
    setCustomPanAccounts,
    revealedPanInputs,
    setRevealedPanInputs,
    accountOverrides,
    setAccountOverrides,
    commitResult,
    previewing,
    committing,
    error,
    setError,
    runningJob,
    setRunningJob,
    guideOpen,
    setGuideOpen,
    confirmReverseId,
    setConfirmReverseId,
    undoDecisions,
    setUndoDecisions,
    repreviewWithPanMap,
    addFiles,
    removeFile,
    clearAllFiles,
    handlePreview,
    handleCommit,
    downloadCsvTemplate,
    mergedAccounts,
    committableItems,
    totalNew,
    totalDups,
    totalConflicts,
    totalSettles,
    totalQuestions,
    totalSnaps,
    unansweredFor,
    unansweredTotal,
    failedPreviewCount,
    totalCommitCount,
    currentStep,
    panIdFor,
  };
}

export type InboxImportState = ReturnType<typeof useInboxImport>;
