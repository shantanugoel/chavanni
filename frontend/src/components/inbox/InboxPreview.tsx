import { CheckCircle2, ChevronDown, ChevronRight, Eye, EyeOff } from "lucide-react";
import React from "react";
import { maskPan, panOptionLabel } from "../../lib/pan";
import type { InboxImportState } from "../../hooks/useInboxImport";
import type { AccountDto, PanDto } from "../../lib/inbox";
import { InboxPreviewItem } from "./InboxPreviewItem";
import { sourceKindLabel } from "../../lib/sourceLabels";

export const InboxPreview: React.FC<{
  s: InboxImportState;
  pans: PanDto[];
  accounts: AccountDto[];
  privacy: boolean;
}> = ({ s, pans, accounts, privacy }) => {
  const { accountOverrides, batchItems, committableItems, committing, confirmLostEdits, customPanAccounts, diffFilter, expandedIds, failedPreviewCount, handleCommit, lostEditMessages, mergedAccounts, missingPoints, needsLostEditConfirmation, panIdFor, panMap, previewing, rereadHasChanges, rereadNothingChanges, repreviewWithPanMap, revealedPanInputs, setAccountOverrides, setBatchItems, setConfirmLostEdits, setCustomPanAccounts, setDiffFilter, setExpandedIds, setPanMap, setRevealedPanInputs, totalCommitCount, totalConflicts, totalSkippedBefore, totalDups, totalNew, totalQuestions, totalSettles, totalSnaps } = s;
  return (
            <div className="cv-card p-4 sm:p-5 space-y-4 border-[var(--cv-rule-strong)]">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-[var(--cv-rule)]">
                <div>
                  <h2 className="text-[16px] font-semibold">
                    {batchItems.length === 1
                      ? `Diff preview: ${batchItems[0].fileName ?? batchItems[0].file.name}`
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
                    {totalConflicts > 0 ? " (skip preselected)" : ""}
                    {totalSkippedBefore > 0 ? (
                      <>
                        , <span className="font-semibold">↺ {totalSkippedBefore} skipped before</span>
                      </>
                    ) : null}
                    , {totalSnaps} closing snapshots
                    {rereadNothingChanges
                      ? " · Nothing changes"
                      : rereadHasChanges
                      ? " · holdings change"
                      : ""}
                    {failedPreviewCount > 0 ? ` · ${failedPreviewCount} failed to parse` : ""}
                  </p>
                </div>

                <div className="flex flex-wrap items-start justify-end gap-3">
                  {missingPoints.length > 0 && (
                    <div
                      role="alert"
                      className="max-w-[360px] p-2.5 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[12px] space-y-1"
                    >
                      <div className="font-semibold text-[var(--cv-warning)]">
                        Before you can commit:
                      </div>
                      <ul className="list-disc pl-4 space-y-0.5">
                        {missingPoints.map((point, idx) => (
                          <li key={idx}>{point}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {lostEditMessages.length > 0 && (
                    <label className="max-w-[260px] flex items-start gap-2 text-[12px] p-2 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)]">
                      <input
                        type="checkbox"
                        checked={confirmLostEdits}
                        onChange={(e) => setConfirmLostEdits(e.target.checked)}
                        aria-label="Confirm that the listed hand edits or deletions will be lost"
                        className="mt-0.5"
                      />
                      <span>
                        I understand {lostEditMessages.length} change
                        {lostEditMessages.length === 1 ? "" : "s"} I made by hand will be lost
                      </span>
                    </label>
                  )}
                  <button
                    type="button"
                    disabled={
                      committableItems.length === 0 ||
                      committing ||
                      previewing ||
                      missingPoints.length > 0 ||
                      needsLostEditConfirmation
                    }
                    onClick={handleCommit}
                    className="px-4 py-2 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] text-[13px] font-semibold disabled:opacity-50 transition-colors"
                  >
                    {committableItems.length === 0
                      ? batchItems.some((it) => it.preview?.already_imported)
                        ? "Already imported"
                        : "Nothing to commit"
                      : missingPoints.length > 0
                      ? `Fix ${missingPoints.length} missing point${missingPoints.length === 1 ? "" : "s"} first`
                      : needsLostEditConfirmation
                      ? `Confirm ${lostEditMessages.length} lost change${lostEditMessages.length === 1 ? "" : "s"} first`
                      : committing
                      ? "Committing…"
                      : rereadNothingChanges
                      ? "Commit re-read (nothing changes)"
                      : rereadHasChanges && totalCommitCount === 0
                      ? "Commit changes"
                      : committableItems.length > 1
                      ? `Commit ${committableItems.length} files (${totalCommitCount} txns)`
                      : `Commit ${totalCommitCount} transaction${totalCommitCount === 1 ? "" : "s"}`}
                  </button>
                </div>
              </div>

              {mergedAccounts.length > 0 && (
                <div className="space-y-2">
                  <h3 className="text-[13px] font-semibold">Whose account is this?</h3>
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
                                    void repreviewWithPanMap(panMap, next);
                                    return;
                                  }
                                  const id = Number(val);
                                  const nextOverrides = {
                                    ...accountOverrides,
                                    [acc.account_key]: id,
                                  };
                                  setAccountOverrides(nextOverrides);
                                  const matched = accounts.find((a) => a.id === id);
                                  if (matched?.owner_pan) {
                                    const nextMap = {
                                      ...panMap,
                                      [acc.account_key]: matched.owner_pan,
                                    };
                                    setPanMap(nextMap);
                                    void repreviewWithPanMap(nextMap, nextOverrides);
                                  } else {
                                    void repreviewWithPanMap(panMap, nextOverrides);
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
                            {item.fileName ?? item.file.name}
                          </span>
                          {prev && (
                            <span className="text-[11px] text-[var(--cv-ink-muted)]">
                              {sourceKindLabel(prev.source_kind)} · +{prev.new_count} new
                              {prev.settles_count > 0 ? `, ≈ ${prev.settles_count} settle trades` : ""}
                              {prev.question_count > 0 ? `, ? ${prev.question_count} to answer` : ""}
                              {(prev.skipped_before_count ?? 0) > 0
                                ? `, ↺ ${prev.skipped_before_count} skipped before`
                                : ""}, ={" "}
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
                        <InboxPreviewItem
                          item={item}
                          privacy={privacy}
                          setBatchItems={setBatchItems}
                          setDiffFilter={setDiffFilter}
                          diffFilter={diffFilter}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
  );
};
