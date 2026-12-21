import React, { useEffect, useRef } from "react";
import { accountNameWithOwner, maskPan, panOptionLabel } from "../../lib/pan";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { cardKey, type AccountDto, type PanDto } from "../../lib/inbox";
import { InboxPreviewItem } from "./InboxPreviewItem";
import { sourceKindLabel } from "../../lib/sourceLabels";
import { maskPanText } from "../../lib/pan";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";
import { IconButton } from "../ui/IconButton";
import {
  CheckCircleIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  EyeIcon,
  EyeOffIcon,
} from "../ui/icons";

export const InboxPreview: React.FC<{
  s: InboxImportState;
  pans: PanDto[];
  accounts: AccountDto[];
  privacy: boolean;
}> = ({ s, pans, accounts, privacy }) => {
  const { accountErrors = {}, accountOverrides, batchItems, choosePan, committableItems, committing, commitBlockedReason = "", confirmLostEdits, customPanAccounts, diffFilter, expandedIds, failedPreviewCount, handleCommit, linkAccount, lostEditMessages, mergedAccounts, missingPoints, needsLostEditConfirmation, panIdFor, panMap, previewFocusTick, previewing, previewReady, rereadHasChanges, rereadNothingChanges, repreviewWithPanMap, revealedPanInputs, setAnswers, setConfirmLostEdits, setCustomPanAccounts, setDiffFilter, setExpandedIds, setRevealedPanInputs, totalCommitCount, totalConflicts, totalSkippedBefore, totalDups, totalNew, totalQuestions, totalSettles, totalSnaps } = s;
  const previewNotReady = previewReady === false;
  const previewHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const firstMissingRef = useRef<HTMLLIElement | null>(null);
  const missingCountRef = useRef(missingPoints.length);
  missingCountRef.current = missingPoints.length;
  useEffect(() => {
    if (!previewFocusTick) return;
    if (missingCountRef.current > 0 && firstMissingRef.current) {
      firstMissingRef.current.focus();
    } else {
      previewHeadingRef.current?.focus();
    }
  }, [previewFocusTick]);
  return (
            <div className="cv-card p-4 sm:p-5 space-y-4 border-rule-strong">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-rule">
                <div>
                  <h2
                    id="inbox-preview-heading"
                    ref={previewHeadingRef}
                    tabIndex={-1}
                    className="text-lg font-medium outline-hidden"
                  >
                    {batchItems.length === 1
                      ? `Diff preview: ${maskPanText(batchItems[0].fileName ?? batchItems[0].file.name)}`
                      : `Batch diff preview: ${batchItems.length} files`}
                  </h2>
                  <p className="max-w-prose text-xs text-ink-muted">
                    <span className="text-gain font-medium">+{totalNew} new</span>,{" "}
                    {totalSettles > 0 && (
                      <>
                        <span className="text-accent font-medium">
                          ≈ {totalSettles} settle broker trades
                        </span>
                        ,{" "}
                      </>
                    )}
                    {totalQuestions > 0 && (
                      <>
                        <span className="text-warning font-medium">
                          ? {totalQuestions} need an answer
                        </span>
                        ,{" "}
                      </>
                    )}
                    <span>= {totalDups} duplicate</span>,{" "}
                    <span className={totalConflicts > 0 ? "text-warning font-semibold" : ""}>
                      ! {totalConflicts} conflict
                    </span>
                    {totalConflicts > 0 ? " (skip preselected)" : ""}
                    {totalSkippedBefore > 0 ? (
                      <>
                        , <span className="font-medium">↺ {totalSkippedBefore} skipped before</span>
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
                      className="max-w-[360px] p-2.5 rounded-md border border-warning bg-warning-soft text-xs space-y-1"
                    >
                      <div className="font-medium text-warning">
                        Before you can commit:
                      </div>
                      <ul className="list-disc pl-4 space-y-0.5">
                        {missingPoints.map((point, idx) => (
                          <li
                            key={idx}
                            ref={idx === 0 ? firstMissingRef : undefined}
                            tabIndex={idx === 0 ? -1 : undefined}
                            className="outline-hidden"
                          >
                            {point}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {lostEditMessages.length > 0 && (
                    <label className="max-w-[260px] flex items-start gap-2 text-xs p-2 rounded-sm border border-warning bg-warning-soft">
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
                  {commitBlockedReason && (
                    <span
                      role="status"
                      className="max-w-[260px] text-xs text-ink-muted self-center"
                    >
                      {commitBlockedReason}
                    </span>
                  )}
                  <Button
                    title={commitBlockedReason || undefined}
                    disabled={
                      committableItems.length === 0 ||
                      committing ||
                      previewing ||
                      previewNotReady ||
                      missingPoints.length > 0 ||
                      needsLostEditConfirmation
                    }
                    onClick={handleCommit}
                    variant="primary"
                    size="md"
                  >
                    {committing
                      ? "Committing…"
                      : previewNotReady
                      ? "Nothing to commit yet"
                      : committableItems.length === 0
                      ? batchItems.some((it) => it.preview?.already_imported)
                        ? "Already imported"
                        : "Nothing to commit yet"
                      : missingPoints.length > 0
                      ? `Fix ${missingPoints.length} missing point${missingPoints.length === 1 ? "" : "s"} first`
                      : needsLostEditConfirmation
                      ? `Confirm ${lostEditMessages.length} lost change${lostEditMessages.length === 1 ? "" : "s"} first`
                      : rereadNothingChanges
                      ? "Commit re-read (nothing changes)"
                      : rereadHasChanges && totalCommitCount === 0
                      ? "Commit changes"
                      : committableItems.length > 1
                      ? `Commit ${committableItems.length} files (${totalCommitCount} txns)`
                      : `Commit ${totalCommitCount} transaction${totalCommitCount === 1 ? "" : "s"}`}
                  </Button>
                </div>
              </div>

              {mergedAccounts.length > 0 && (
                <div className="space-y-2">
                  <h3 className="text-sm font-medium">Whose account is this?</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {mergedAccounts.map((acc) => {
                      const key = cardKey(acc);
                      const isCustom = !!customPanAccounts[key] || pans.length === 0;
                      return (
                        <div
                          key={key}
                          className="p-3 rounded-md border border-rule bg-surface space-y-2"
                        >
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                            <div className="min-w-0">
                              <div className="text-sm font-medium break-words">
                                {accountNameWithOwner(
                                  `${acc.institution} · ${acc.external_id}`,
                                  panMap[key] ||
                                    (acc.owner_choice_required ? "" : acc.existing_pan) ||
                                    acc.detected_pan ||
                                    acc.confirmed_pan
                                )}
                              </div>
                              <div className="text-2xs text-ink-muted">
                                {acc.is_secondary_joint_copy
                                  ? "Secondary joint copy (skipped)"
                                  : acc.owner_choice_required
                                  ? "Choose whose file this is"
                                  : acc.needs_confirmation
                                  ? "Confirm PAN before commit"
                                  : "Matched existing PAN"}
                              </div>
                              {batchItems.length > 1 && (
                                <div className="text-2xs text-ink-muted break-all">
                                  File:{" "}
                                  {Array.from(
                                    new Set(
                                      batchItems
                                        .filter((it) =>
                                          (it.preview?.unconfirmed_accounts ?? []).some(
                                            (a) => cardKey(a) === cardKey(acc)
                                          )
                                        )
                                        .map((it) => maskPanText(it.fileName ?? it.file.name))
                                    )
                                  ).join(", ")}
                                </div>
                              )}
                            </div>
                            {!isCustom ? (
                              <Select
                                aria-label={`PAN for ${acc.institution} ${acc.external_id}`}
                                disabled={previewing || committing}
                                value={panIdFor(panMap[key] || "")}
                                onChange={(e) => {
                                  if (e.target.value === "__custom__") {
                                    setCustomPanAccounts((p) => ({
                                      ...p,
                                      [key]: true,
                                    }));
                                    void repreviewWithPanMap(choosePan(key, ""));
                                  } else {
                                    const chosen = pans.find(
                                      (p) => p.pan_id === e.target.value
                                    );
                                    void repreviewWithPanMap(
                                      choosePan(key, chosen?.pan ?? "")
                                    );
                                  }
                                }}
                                fieldSize="xs"
                                mono className="max-w-[165px]"
                              >
                                <option value="">Select PAN…</option>
                                {pans.map((p) => (
                                  <option key={p.pan_id} value={p.pan_id}>
                                    {panOptionLabel(p)}
                                  </option>
                                ))}
                                <option value="__custom__">Other PAN…</option>
                              </Select>
                            ) : (
                              <div className="flex items-center gap-1">
                                <Input
                                  type={
                                    !privacy && revealedPanInputs[key]
                                      ? "text"
                                      : "password"
                                  }
                                  aria-label={`PAN for ${acc.institution} ${acc.external_id}`}
                                  autoComplete="off"
                                  value={panMap[key] || ""}
                                  onChange={(e) =>
                                    choosePan(key, e.target.value.toUpperCase())
                                  }
                                  onBlur={() => void repreviewWithPanMap(panMap)}
                                  placeholder="ABCDE1234F"
                                  fieldSize="sm"
                                  mono className="w-28"
                                />
                                {(privacy || !revealedPanInputs[key]) &&
                                  (panMap[key] || "").length >= 4 && (
                                    <span
                                      className="font-mono text-2xs text-ink-muted"
                                      aria-label="PAN hidden"
                                    >
                                      {maskPan(panMap[key])}
                                    </span>
                                  )}
                                {!privacy && (
                                  <IconButton
                                    onClick={() =>
                                      setRevealedPanInputs((r) => ({
                                        ...r,
                                        [key]: !r[key],
                                      }))
                                    }
                                     className="w-6 shrink-0"
                                    aria-label={
                                      revealedPanInputs[key] ? "Hide PAN" : "Reveal PAN"
                                    }
                                    aria-pressed={!!revealedPanInputs[key]}
                                    title={revealedPanInputs[key] ? "Hide PAN" : "Reveal PAN"}
                                  >
                                    {revealedPanInputs[key] ? (
                                      <EyeOffIcon className="size-3.5" />
                                    ) : (
                                      <EyeIcon className="size-3.5" />
                                    )}
                                  </IconButton>
                                )}
                                {pans.length > 0 && (
                                  <Button
                                    disabled={previewing || committing}
                                    onClick={() =>
                                      setCustomPanAccounts((p) => ({
                                        ...p,
                                        [key]: false,
                                      }))
                                    }
                                    variant="link"
                                    size="xs"
                                  >
                                    List
                                  </Button>
                                )}
                              </div>
                            )}
                          </div>

                          {accountErrors[key] && (
                            <div
                              role="alert"
                              className="p-2 rounded-sm border border-error bg-error-soft text-error text-xs leading-snug"
                            >
                              {accountErrors[key]}
                            </div>
                          )}

                          {!acc.is_secondary_joint_copy && accounts.length > 0 && (
                            <label className="flex items-center justify-between gap-2 text-2xs text-ink-muted">
                              <span>Link to existing account</span>
                              <Select
                                value={accountOverrides[key] ?? ""}
                                disabled={previewing || committing}
                                onChange={(e) =>
                                  linkAccount(
                                    key,
                                    accounts.find((a) => a.id === Number(e.target.value)) ?? null
                                  )
                                }
                                fieldSize="xs"
                                className="max-w-[210px]"
                              >
                                <option value="">Auto (create or match)</option>
                                {accounts.map((a) => (
                                  <option key={a.id} value={a.id}>
                                    {a.institution} · {a.external_id} (
                                    {a.owner_pan ? maskPan(a.owner_pan) : "No PAN"})
                                  </option>
                                ))}
                              </Select>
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
                      data-testid="import-file-card"
                      className="overflow-hidden rounded-md border border-rule bg-surface-raised"
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedIds((p) => ({ ...p, [item.id]: !p[item.id] }))
                        }
                        className="w-full px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-left transition-colors hover:bg-surface-sunken active:bg-hover focus-visible:-outline-offset-2"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {isOpen ? (
                            <ChevronDownIcon className="w-4 h-4 shrink-0 text-ink-muted" />
                          ) : (
                            <ChevronRightIcon className="w-4 h-4 shrink-0 text-ink-muted" />
                          )}
                          <span className="font-medium text-sm truncate">
                            {maskPanText(item.fileName ?? item.file.name)}
                          </span>
                          {prev && (
                            <span className="text-2xs text-ink-muted">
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
                        <div className="flex items-center gap-2 text-2xs shrink-0">
                          {item.error && (
                            <Badge tone="negative">
                              Parse error
                            </Badge>
                          )}
                          {item.answerNotice && (
                            <Badge
                              title={item.answerNotice}
                              tone="warning"
                            >
                              Answer reset
                            </Badge>
                          )}
                          {item.commitError && (
                            <Badge tone="negative">
                              Commit error
                            </Badge>
                          )}
                          {item.commitResult && (
                            <Badge tone="positive">
                              <CheckCircleIcon className="w-3 h-3" />
                              Committed +{item.commitResult.inserted_events}
                              {(item.commitResult.settled_events ?? 0) +
                                (item.commitResult.settled_stored_rows ?? 0) >
                              0
                                ? ` · settled ${(item.commitResult.settled_events ?? 0) + (item.commitResult.settled_stored_rows ?? 0)}`
                                : ""}
                            </Badge>
                          )}
                          {prev?.already_imported && (
                            <Badge>
                              Already imported
                            </Badge>
                          )}
                        </div>
                      </button>


                      {isOpen && (
                        <InboxPreviewItem
                          item={item}
                          privacy={privacy}
                          setAnswers={setAnswers}
                          setDiffFilter={setDiffFilter}
                          diffFilter={diffFilter}
                          previewWithMapping={s.previewWithMapping}
                          previewBusy={previewing || committing}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
  );
};
