import React, { useState } from "react";
import { maskPan, maskPanText } from "../../lib/pan";
import { maskInrText } from "../../lib/privacy";
import { Money } from "../money/Money";
import type { InboxImportState } from "../../hooks/useInboxImport";
import type { BatchItem, DiffFilter } from "../../lib/inbox";
import { UnknownFileGuidance } from "./UnknownFileGuidance";
import { ColumnMappingPanel } from "./ColumnMappingPanel";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Select } from "../ui/Field";
import { SegmentedControl } from "../ui/SegmentedControl";
import { AlertIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

export const InboxPreviewItem: React.FC<{
  item: BatchItem;
  privacy: boolean;
  setAnswers: InboxImportState["setAnswers"];
  setDiffFilter: React.Dispatch<React.SetStateAction<Record<string, DiffFilter>>>;
  diffFilter: Record<string, DiffFilter>;
  previewWithMapping?: InboxImportState["previewWithMapping"];
  previewBusy?: boolean;
}> = ({
  item,
  privacy,
  setAnswers,
  setDiffFilter,
  diffFilter,
  previewWithMapping,
  previewBusy,
}) => {
  const [mappingOpen, setMappingOpen] = useState(false);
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
                        if (activeDiffFilter === "conflict") return d.status === "conflict" && !d.skipped_before;
                        if (activeDiffFilter === "skipped_before") return d.status === "conflict" && !!d.skipped_before;
                        return d.status === activeDiffFilter;
                      })
                    : [];
  return (
                        <div className="p-3.5 pt-3 border-t border-rule space-y-3 bg-surface-raised">
                          {item.unknownFile ? (
                            <UnknownFileGuidance
                              info={item.unknownFile}
                              onMatchColumns={
                                previewWithMapping
                                  ? () => setMappingOpen((v) => !v)
                                  : undefined
                              }
                            />
                          ) : item.mappingOffer ? (
                            <div
                              role="alert"
                              className="p-2.5 rounded-md border border-error bg-error-soft text-error text-xs space-y-2"
                            >
                              <div>{item.error ?? item.mappingOffer.message}</div>
                              {previewWithMapping && item.mappingOffer.can_match_columns !== false && (
                                <Button
                                  onClick={() => setMappingOpen((v) => !v)}
                                  variant="primary"
                                  size="sm"
                                >
                                  Match the columns yourself
                                </Button>
                              )}
                            </div>
                          ) : (
                            item.error && (
                              <div className="p-2.5 rounded-md border border-error bg-error-soft text-error text-xs">
                                {item.error}
                              </div>
                            )
                          )}
                          {prev?.source_kind === "column_mapping" &&
                            previewWithMapping &&
                            !mappingOpen && (
                              <div>
                                <Button
                                  onClick={() => setMappingOpen(true)}
                                  variant="secondary"
                                  size="sm"
                                >
                                  Change the column matching
                                </Button>
                              </div>
                            )}
                          {mappingOpen && previewWithMapping && (
                            <ColumnMappingPanel
                              file={item.file}
                              fileName={maskPanText(item.fileName ?? item.file.name)}
                              initialMapping={
                                item.mapping ??
                                (prev?.column_mapping as Record<string, unknown> | null | undefined) ??
                                null
                              }
                              onClose={() => setMappingOpen(false)}
                              previewBusy={!!previewBusy}
                              onContinue={async (mapping) => {
                                await previewWithMapping(item.id, mapping);
                                setMappingOpen(false);
                                window.requestAnimationFrame(() => {
                                  window.requestAnimationFrame(() => {
                                    document
                                      .getElementById("inbox-preview-heading")
                                      ?.focus();
                                  });
                                });
                              }}
                            />
                          )}
                          {item.previewNotice && (
                            <div
                              role="status"
                              className="p-2.5 rounded-md border border-rule bg-surface text-xs"
                            >
                              {item.previewNotice}
                            </div>
                          )}
                          {item.answerNotice && (
                            <div
                              role="status"
                              className="p-2.5 rounded-md border border-warning bg-warning-soft text-warning text-xs"
                            >
                              {item.answerNotice}
                            </div>
                          )}
                          {item.commitError && (
                            <div className="p-2.5 rounded-md border border-error bg-error-soft text-error text-xs">
                              {item.commitError}
                            </div>
                          )}
                          {prev && prev.warnings.length > 0 && (
                            <div className="p-2.5 rounded-md border border-warning bg-warning-soft text-warning text-xs space-y-1">
                              <div className="font-medium flex items-center gap-1.5">
                                <AlertIcon className="w-3.5 h-3.5 shrink-0" />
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

                          {prev?.already_imported && (
                            <div
                              role="note"
                              className="p-2.5 rounded-md border border-rule bg-surface text-xs space-y-1"
                            >
                              <div className="font-medium">This file is already imported.</div>
                              <p className="max-w-prose text-ink-muted leading-snug">
                                Importing it again does not bring back rows removed with Remove
                                holding. To bring them back, undo every import that holds those rows
                                in Inbox → Import history and import the files again, or enter the
                                transactions by hand. A holding entered by hand has no import to undo.
                              </p>
                            </div>
                          )}
                          {prev?.reread && (
                            <div className="p-2.5 rounded-md border border-rule bg-surface text-xs space-y-2">
                              <div className="font-medium">
                                Read this file again: undo this import, then import the saved file.
                              </div>
                              {prev.reread.unanswered ? (
                                <div className="text-warning">
                                  Answer the questions below to see how the units change.
                                </div>
                              ) : prev.reread.nothing_changes ? (
                                <div className="font-medium text-gain">
                                  Nothing changes in your holdings.
                                </div>
                              ) : prev.reread.holding_changes.length > 0 ? (
                                <ScrollArea label="Units before and after" frame="none">
                                  <table className="cv-ledger-table">
                                    <thead>
                                      <tr>
                                        <th>Holding</th>
                                        <th className="num">Units <br />before</th>
                                        <th className="num">Units <br />after</th>
                                      </tr>
                                    </thead>
                                    <tbody>
                                      {prev.reread.holding_changes.map((c, idx) => (
                                        <tr key={`${c.person}-${c.account}-${c.name}-${idx}`}>
                                          <td className="whitespace-normal">
                                            <div className="font-medium">{c.name}</div>
                                            <div className="text-2xs text-ink-muted">
                                              {c.person} · {c.account}
                                            </div>
                                          </td>
                                          <td className="num">{c.units_before}</td>
                                          <td className="num">{c.units_after}</td>
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </ScrollArea>
                              ) : (
                                <div className="text-ink-muted">
                                  Units before and after are the same for every holding; rows or statement balances change.
                                </div>
                              )}
                              <p className="max-w-prose text-ink-muted">
                                The notices and the list of rows compare the file with your data
                                without this import, so rows you already have can show as new.
                              </p>
                              {prev.reread.undo_decisions.length > 0 && (
                                <div className="space-y-1">
                                  <div className="font-medium">
                                    Undo will decide these for you because nobody was asked:
                                  </div>
                                  <ul className="list-disc pl-5 space-y-0.5">
                                    {prev.reread.undo_decisions.map((d, idx) => (
                                      <li key={`${d.import_file_id}-${idx}`}>
                                        {maskPanText(d.what_was_done)}{" "}
                                        <span className="text-ink-muted">{maskPanText(d.if_wrong)}</span>
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                              {prev.reread.lost_edits.length > 0 && (
                                <div className="p-2 rounded-sm border border-warning bg-warning-soft text-warning space-y-1">
                                  <div className="font-medium">
                                    These changes you made by hand will be lost:
                                  </div>
                                  <ul className="list-disc pl-5 space-y-0.5">
                                    {prev.reread.lost_edits.map((edit, idx) => (
                                      <li key={idx}>{edit.message}</li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                            </div>
                          )}

                          {prev && (
                            <div className="space-y-2">
                              <SegmentedControl<DiffFilter>
                                ariaLabel="Filter preview rows"
                                value={activeDiffFilter}
                                onChange={(next) =>
                                  setDiffFilter((p) => ({ ...p, [item.id]: next }))
                                }
                                options={[
                                  { value: "all", label: `All (${prev.diff_events.length})` },
                                  { value: "new", label: `+ New (${prev.new_count})` },
                                  ...(prev.settles_count > 0
                                    ? [{ value: "settles" as const, label: `≈ Settles (${prev.settles_count})` }]
                                    : []),
                                  ...(prev.question_count > 0
                                    ? [{ value: "question" as const, label: `? Questions (${prev.question_count})` }]
                                    : []),
                                  ...((prev.skipped_before_count ?? 0) > 0
                                    ? [
                                        {
                                          value: "skipped_before" as const,
                                          label: `↺ Skipped before (${prev.skipped_before_count ?? 0})`,
                                        },
                                      ]
                                    : []),
                                  { value: "conflict", label: `! Conflicts (${prev.conflict_count})` },
                                  { value: "duplicate", label: `= Duplicates (${prev.duplicate_count})` },
                                ]}
                              />

                              {(prev.depository_groups ?? []).map((g) => (
                                <div
                                  key={g.group_key}
                                  className="p-2.5 rounded-md border border-rule bg-surface text-xs space-y-1.5"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div>
                                      <span className="font-medium">{g.instrument_name}</span>
                                      {g.pan && (
                                        <span className="ml-1.5 font-mono text-2xs text-ink-muted">
                                          {maskPan(g.pan)}
                                        </span>
                                      )}
                                    </div>
                                    <div className="text-2xs text-ink-muted">
                                      Add: {Number(g.add_units) > 0 ? "+" : ""}
                                      {g.add_units} units · Skip: {Number(g.skip_units) > 0 ? "+" : ""}
                                      {g.skip_units} units
                                    </div>
                                  </div>
                                  {g.needs_answer ? (
                                    <>
                                      <div className="text-warning">{g.reason}</div>
                                      <Select
                                        aria-label={`Depository answer for ${g.instrument_name} ${g.pan ? maskPan(g.pan) : ""}`}
                                        value={item.depositoryAnswers[g.group_key] || ""}
                                        onChange={(e) =>
                                          setAnswers(item.id, {
                                            depositoryAnswers: { [g.group_key]: e.target.value },
                                          })
                                        }
                                        fieldSize="xs"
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
                                          {g.suggested_answer === "add" ? " (suggested)" : ""}
                                        </option>
                                        <option value="skip">
                                          {g.question_kind === "credit" || g.question_kind === "bonus"
                                            ? "Skip (already counted)"
                                            : "Skip (leave the units)"}
                                          {g.suggested_answer === "skip" ? " (suggested)" : ""}
                                        </option>
                                      </Select>
                                    </>
                                  ) : (
                                    <div className="text-ink-muted">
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
                                <div className="p-2.5 rounded-md border border-accent bg-accent-soft text-xs space-y-1">
                                  <div className="font-medium text-accent">
                                    Settles {(prev.settled_depository ?? []).length} depository row
                                    {(prev.settled_depository ?? []).length === 1 ? "" : "s"} already in your
                                    ledger
                                  </div>
                                  <p className="max-w-prose text-ink-muted">
                                    These trades are the shares your depository statement credited or
                                    debited. The units stay counted once, with the cost and date from
                                    these trades. Undoing this import brings the depository rows back.
                                  </p>
                                  <ul className="space-y-0.5">
                                    {(prev.settled_depository ?? []).map((r) => (
                                      <li key={r.event_id}>
                                        <span className="font-mono">#{r.event_id}</span>{" "}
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

                              <ScrollArea label="Transactions in this file" className="max-h-[340px]">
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
                                            <Badge
                                              tone={alreadyCounted
                                                  ? "neutral"
                                                  : d.status === "new"
                                                  ? "positive"
                                                  : d.status === "settles"
                                                  ? "accent"
                                                  : d.status === "conflict" ||
                                                      d.status === "question" ||
                                                      d.status === "problem"
                                                  ? d.skipped_before
                                                    ? "neutral"
                                                    : "warning"
                                                  : "neutral"} className="whitespace-nowrap"
                                            >
                                              {alreadyCounted
                                                ? "Already counted"
                                                : d.status === "new"
                                                ? "+ New"
                                                : d.status === "settles"
                                                ? "≈ Settles trades"
                                                : d.status === "question"
                                                ? "? Needs answer"
                                                : d.status === "problem"
                                                ? "! Problem"
                                                : d.status === "conflict"
                                                ? d.skipped_before
                                                  ? "Skipped before"
                                                  : "! Conflict"
                                                : "= Duplicate"}
                                            </Badge>
                                          </td>
                                          <td className="font-mono text-xs whitespace-nowrap">
                                            {d.trade_date}
                                          </td>
                                          <td>{d.event_type}</td>
                                          <td className="font-medium">{d.instrument_name}</td>
                                          <td className="text-xs text-ink-muted">
                                            {d.account_label}
                                          </td>
                                          <td className="num">{Number(d.quantity).toFixed(4)}</td>
                                          <td className="num">
                                            {alreadyCounted ? (
                                              <span className="text-ink-muted">—</span>
                                            ) : (
                                              <Money value={d.amount} privacy={privacy} decimals={2} />
                                            )}
                                          </td>
                                          <td className="text-xs text-ink-muted">
                                            <div>{privacy ? maskInrText(d.reason) : d.reason}</div>
                                            {d.status === "conflict" && (
                                              <Select
                                                aria-label={`Conflict resolution for row ${rowIdx}`}
                                                value={item.conflictResolutions[rowIdx] || "skip"}
                                                onChange={(e) =>
                                                  setAnswers(item.id, {
                                                    conflictResolutions: { [rowIdx]: e.target.value },
                                                  })
                                                }
                                                fieldSize="xs"
                                                className="mt-1"
                                              >
                                                <option value="skip">
                                                  {d.skipped_before
                                                    ? "Skip again (keep existing)"
                                                    : "Skip (keep existing)"}
                                                </option>
                                                <option value="keep_both">Keep both</option>
                                                {d.conflicting_event_id !== null &&
                                                  d.conflicting_event_id !== undefined && (
                                                    <option value="replace_existing">
                                                      Replace existing (#{d.conflicting_event_id})
                                                    </option>
                                                  )}
                                              </Select>
                                            )}

                                          </td>
                                        </tr>
                                      );
                                    })}
                                  </tbody>
                                </table>
                              </ScrollArea>
                            </div>
                          )}
                        </div>
  );
};
