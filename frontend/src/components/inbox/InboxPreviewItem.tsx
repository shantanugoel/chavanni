import React, { useState } from "react";
import { maskPan, maskPanText } from "../../lib/pan";
import { maskInrText, screenText } from "../../lib/privacy";
import { hidesEventUnitsAndPrice } from "../../lib/holdingsPanel";
import { isBalanceAsset } from "../../lib/manualAccounts";
import { Money } from "../money/Money";
import type { InboxImportState } from "../../hooks/useInboxImport";
import type { BatchItem, DiffFilter } from "../../lib/inbox";
import { UnknownFileGuidance } from "./UnknownFileGuidance";
import { ColumnMappingPanel } from "./ColumnMappingPanel";
import { Badge, Button, Callout, SegmentedControl, Select } from "../ui";
import { recipeStatusLabel, recipeStatusTone } from "../../lib/recipeStatus";
import { formatUnits, groupDigits } from "../../lib/units";
import { eventTypeLabel } from "../../lib/labels";

export const InboxPreviewItem: React.FC<{
  item: BatchItem;
  privacy: boolean;
  setAnswers: InboxImportState["setAnswers"];
  setDiffFilter: React.Dispatch<React.SetStateAction<Record<string, DiffFilter>>>;
  diffFilter: Record<string, DiffFilter>;
  previewWithMapping?: InboxImportState["previewWithMapping"];
  previewWithRecipe?: InboxImportState["previewWithRecipe"];
  previewBusy?: boolean;
  commitBusy?: boolean;
  otherFilesWait?: boolean;
  onReadAgain?: (importId: number) => void;
}> = ({
  item,
  privacy,
  setAnswers,
  setDiffFilter,
  diffFilter,
  previewWithMapping,
  previewWithRecipe,
  previewBusy,
  commitBusy = false,
  otherFilesWait = false,
  onReadAgain,
}) => {
  const [mappingOpen, setMappingOpen] = useState(false);
  const prev = item.preview;
  /** A holding's units before or after a re-read; for EPF, PPF and FDs they are its balance. */
  const holdingFigure = (value: string, kind: string) =>
    isBalanceAsset(kind) ? <Money value={value} privacy={privacy} decimals={2} /> : groupDigits(value);
  const leftOut = prev ? prev.conflict_count + (prev.skipped_before_count ?? 0) : 0;
  const existingImportId = prev?.existing_import_id ?? null;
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
                          {item.recipeAmbiguous ? (
                            <div role="alert">
                              <Callout tone="warning" title={item.recipeAmbiguous.message}>
                                <div className="flex flex-wrap gap-2">
                                  {item.recipeAmbiguous.recipes.map((r) => (
                                    <Button
                                      key={r.id}
                                      disabled={previewBusy || !previewWithRecipe}
                                      onClick={() => {
                                        void previewWithRecipe?.(item.id, r.id)?.catch(() => {});
                                      }}
                                    >
                                      <span>Use {r.name}</span>
                                      <Badge tone={recipeStatusTone(r.status)}>{recipeStatusLabel(r.status)}</Badge>
                                    </Button>
                                  ))}
                                  {previewWithMapping &&
                                    item.recipeAmbiguous.can_match_columns !== false && (
                                      <Button onClick={() => setMappingOpen((v) => !v)}>
                                        Match the columns yourself
                                      </Button>
                                    )}
                                </div>
                              </Callout>
                            </div>
                          ) : item.unknownFile ? (
                            <UnknownFileGuidance
                              info={item.unknownFile}
                              onMatchColumns={
                                previewWithMapping
                                  ? () => setMappingOpen((v) => !v)
                                  : undefined
                              }
                            />
                          ) : item.mappingOffer ? (
                            <Callout tone="error">
                              <div className="space-y-2">
                              <div>{item.error ?? item.mappingOffer.message}</div>
                              {previewWithMapping && item.mappingOffer.can_match_columns !== false && (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  onClick={() => setMappingOpen((v) => !v)}
                                >
                                  Match the columns yourself
                                </Button>
                              )}
                              </div>
                            </Callout>
                          ) : (
                            item.error && (
                              <Callout tone="error">{item.error}</Callout>
                            )
                          )}
                          {prev?.transcribed_by_agent && (
                            <div
                              role="status"
                              className="p-2.5 rounded-box border border-warning/60 bg-warning-soft text-sm text-warning font-semibold"
                            >
                              Transcribed by an agent — check every row, date, and amount before
                              adding to your ledger.
                            </div>
                          )}
                          {prev?.recipe && (
                            <div
                              role="status"
                              className={`p-2.5 rounded-box border text-sm flex flex-wrap items-center justify-between gap-2 ${
                                prev.recipe.status === "unverified"
                                  ? "border-warning bg-warning-soft"
                                  : "border-rule bg-surface"
                              }`}
                            >
                              <div className="space-y-0.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span>
                                    Matched recipe:{" "}
                                    <strong className="text-ink">
                                      {prev.recipe.name}
                                    </strong>
                                  </span>
                                  <Badge tone={recipeStatusTone(prev.recipe.status)}>
                                    {recipeStatusLabel(prev.recipe.status)}
                                  </Badge>
                                </div>
                                {prev.recipe.status === "unverified" && (
                                  <div className="text-xs text-warning">
                                    This user-loaded recipe is unverified. Check every row, date,
                                    and total below before adding to your ledger.
                                  </div>
                                )}
                              </div>
                              {previewWithMapping && !mappingOpen && (
                                <Button
                                  size="sm"
                                  onClick={() => setMappingOpen(true)}
                                >
                                  Match the columns yourself
                                </Button>
                              )}
                            </div>
                          )}
                          {prev?.source_kind === "column_mapping" &&
                            !prev?.recipe &&
                            previewWithMapping &&
                            !mappingOpen && (
                              <div>
                                <Button variant="secondary" size="sm" onClick={() => setMappingOpen(true)}>
                                  Change the column matching
                                </Button>
                              </div>
                            )}
                          {mappingOpen && previewWithMapping && (
                            <ColumnMappingPanel
                              privacy={privacy}
                              file={item.file}
                              fileName={maskPanText(item.fileName ?? item.file.name)}
                              initialMapping={
                                item.mapping ??
                                item.unknownFile?.recipe_mapping ??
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
                            <div role="status">
                              <Callout>{item.previewNotice}</Callout>
                            </div>
                          )}
                          {item.answerNotice && (
                            <div role="status">
                              <Callout tone="warning">{item.answerNotice}</Callout>
                            </div>
                          )}
                          {item.commitError && (
                            <Callout tone="error">{item.commitError}</Callout>
                          )}
                          {prev && (prev.instrument_questions?.length ?? 0) > 0 && (
                            <div className="space-y-2">
                              {prev.instrument_questions!.map((q) => {
                                const selected = item.instrumentAnswers?.[q.instrument_key];
                                const candidateList =
                                  (q.candidates?.length ?? 0) > 0
                                    ? q.candidates!
                                    : q.candidate_instrument_id != null && q.candidate_name
                                      ? [
                                          {
                                            instrument_id: q.candidate_instrument_id,
                                            name: q.candidate_name,
                                            ticker: q.ticker ?? null,
                                            isin: q.candidate_isin ?? null,
                                            exchange: q.candidate_exchange ?? null,
                                            currency: "INR",
                                          },
                                        ]
                                      : [];
                                return (
                                  <Callout
                                    key={q.instrument_key}
                                    tone="warning"
                                    title={q.prompt}
                                  >
                                    <div className="mt-2 flex flex-wrap items-center gap-2">
                                      {candidateList.map((cand) => {
                                        const useValue = `use_existing:${cand.instrument_id}`;
                                        const label = cand.isin
                                          ? `Use ${cand.name} (${cand.isin})`
                                          : cand.ticker && cand.ticker !== cand.name
                                            ? `Use ${cand.ticker} — ${cand.name}`
                                            : `Same as ${cand.name}`;
                                        return (
                                          <Button
                                            key={cand.instrument_id}
                                            size="sm"
                                            variant={selected === useValue ? "primary" : "secondary"}
                                            disabled={commitBusy}
                                            aria-pressed={selected === useValue}
                                            onClick={() =>
                                              setAnswers(item.id, {
                                                instrumentAnswers: { [q.instrument_key]: useValue },
                                              })
                                            }
                                          >
                                            {label}
                                          </Button>
                                        );
                                      })}
                                      <Button
                                        size="sm"
                                        variant={selected === "different_share" ? "primary" : "secondary"}
                                        disabled={commitBusy}
                                        aria-pressed={selected === "different_share"}
                                        onClick={() =>
                                          setAnswers(item.id, {
                                            instrumentAnswers: { [q.instrument_key]: "different_share" },
                                          })
                                        }
                                      >
                                        {candidateList.length === 0
                                          ? "Save as a separate share"
                                          : "Save as a different share"}
                                      </Button>
                                    </div>
                                  </Callout>
                                );
                              })}
                            </div>
                          )}

                          {prev && prev.warnings.length > 0 && (
                            <Callout
                              tone="warning"
                              title={<>Parser &amp; reconciliation notices ({prev.warnings.length})</>}
                            >
                              <ul className="list-disc pl-5 space-y-0.5 text-sm">
                                {prev.warnings.map((w, wi) => (
                                  <li key={wi}>{privacy ? maskInrText(w) : w}</li>
                                ))}
                              </ul>
                            </Callout>
                          )}

                          {prev?.already_imported && (
                            <div role="note">
                              <Callout title="This file is already imported.">
                              {leftOut > 0 && (
                                <p className="mb-2 text-ink">
                                  {leftOut === 1 ? "1 row was" : `${leftOut} rows were`} left out
                                  because you may already have {leftOut === 1 ? "it" : "them"}.{" "}
                                  {otherFilesWait
                                    ? "Finish the other files first, then you can read this file again and choose what to add."
                                    : "Read this file again to choose what to add."}
                                </p>
                              )}
                              {existingImportId !== null && onReadAgain && !otherFilesWait && (
                                <Button
                                  size="sm"
                                  className="mb-2"
                                  disabled={previewBusy}
                                  onClick={() => onReadAgain(existingImportId)}
                                >
                                  Read this file again
                                </Button>
                              )}
                              <p className="leading-snug">
                                Importing it again does not bring back rows removed with Remove
                                holding. To bring them back, undo every import that holds those rows
                                in Inbox → History and import the files again, or enter the
                                transactions by hand. A holding entered by hand has no import to undo.
                              </p>
                              </Callout>
                            </div>
                          )}
                          {prev?.reread && (
                            <div className="p-2.5 rounded-box border border-rule bg-surface text-sm space-y-2">
                              <div className="font-semibold">
                                Read this file again: undo this import, then import the saved file.
                              </div>
                              {prev.reread.unanswered ? (
                                <div className="text-warning">
                                  Answer the questions below to see how the units change.
                                </div>
                              ) : prev.reread.nothing_changes ? (
                                <div className="font-semibold text-gain">
                                  Nothing changes in your holdings.
                                </div>
                              ) : prev.reread.holding_changes.length > 0 ? (
                                <div className="overflow-x-auto" tabIndex={0}>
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
                                            <div className="font-semibold">{c.name}</div>
                                            <div className="text-xs text-ink-muted">
                                              {c.person} · {c.account}
                                            </div>
                                          </td>
                                          <td className="num">{holdingFigure(c.units_before, c.instrument_kind)}</td>
                                          <td className="num">{holdingFigure(c.units_after, c.instrument_kind)}</td>
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </div>
                              ) : (
                                <div className="text-ink-muted">
                                  Units before and after are the same for every holding; rows or statement balances change.
                                </div>
                              )}
                              <p className="text-ink-muted">
                                The notices and the list of rows compare the file with your data
                                without this import, so rows you already have can show as new.
                              </p>
                              {prev.reread.undo_decisions.length > 0 && (
                                <div className="space-y-1">
                                  <div className="font-semibold">
                                    Undo will decide these for you because nobody was asked:
                                  </div>
                                  <ul className="list-disc pl-5 space-y-0.5">
                                    {prev.reread.undo_decisions.map((d, idx) => (
                                      <li key={`${d.import_file_id}-${idx}`}>
                                        {screenText(d.what_was_done, privacy)}{" "}
                                        <span className="text-ink-muted">{screenText(d.if_wrong, privacy)}</span>
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                              {prev.reread.lost_edits.length > 0 && (
                                <Callout tone="warning" title="These changes you made by hand will be lost:">
                                  <ul className="list-disc pl-5 space-y-0.5">
                                    {prev.reread.lost_edits.map((edit, idx) => (
                                      <li key={idx}>{screenText(edit.message, privacy)}</li>
                                    ))}
                                  </ul>
                                </Callout>
                              )}
                            </div>
                          )}

                          {prev && (
                            <div className="space-y-2">
                              <SegmentedControl<DiffFilter>
                                label="Show rows"
                                size="sm"
                                value={activeDiffFilter}
                                onValueChange={(fid) =>
                                  setDiffFilter((p) => ({ ...p, [item.id]: fid }))
                                }
                                items={[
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
                                  className="p-2.5 rounded-box border border-rule bg-surface text-sm space-y-1.5"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div>
                                      <span className="font-semibold">{g.instrument_name}</span>
                                      {g.pan && (
                                        <span className="ml-1.5 font-mono-code text-xs text-ink-muted">
                                          {maskPan(g.pan)}
                                        </span>
                                      )}
                                    </div>
                                    <div className="text-xs text-ink-muted">
                                      Add: {Number(g.add_units) > 0 ? "+" : ""}
                                      {g.add_units} units · Skip: {Number(g.skip_units) > 0 ? "+" : ""}
                                      {g.skip_units} units
                                    </div>
                                  </div>
                                  {g.needs_answer ? (
                                    <>
                                      <div className="text-warning">{g.reason}</div>
                                      <Select
                                        label={`Depository answer for ${g.instrument_name} ${g.pan ? maskPan(g.pan) : ""}`}
                                        size="sm"
                                        disabled={commitBusy}
                                        value={item.depositoryAnswers[g.group_key] || ""}
                                        onValueChange={(value) =>
                                          setAnswers(item.id, {
                                            depositoryAnswers: { [g.group_key]: value },
                                          })
                                        }
                                        className="max-w-80"
                                        options={[
                                          { value: "", label: "Choose…" },
                                          {
                                            value: "add",
                                            label: `${
                                              g.question_kind === "bonus"
                                                ? "Add as bonus (cost ₹0)"
                                                : g.question_kind === "credit"
                                                ? g.add_keeps_cost
                                                  ? "Add as transfer in (keeps its recorded cost)"
                                                  : "Add as transfer in (cost unknown)"
                                                : g.question_kind === "market_sale"
                                                ? "Add as a sale (price unknown)"
                                                : "Add as transfer out"
                                            }${g.suggested_answer === "add" ? " (suggested)" : ""}`,
                                          },
                                          {
                                            value: "skip",
                                            label: `${
                                              g.question_kind === "credit" || g.question_kind === "bonus"
                                                ? "Skip (already counted)"
                                                : "Skip (leave the units)"
                                            }${g.suggested_answer === "skip" ? " (suggested)" : ""}`,
                                          },
                                        ]}
                                      />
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
                                <Callout
                                  title={
                                    <>
                                      Settles {(prev.settled_depository ?? []).length} depository row
                                      {(prev.settled_depository ?? []).length === 1 ? "" : "s"} already in your
                                      ledger
                                    </>
                                  }
                                >
                                  <p>
                                    These trades are the shares your depository statement credited or
                                    debited. The units stay counted once, with the cost and date from
                                    these trades. Undoing this import brings the depository rows back.
                                  </p>
                                  <ul className="space-y-0.5">
                                    {(prev.settled_depository ?? []).map((r) => (
                                      <li key={r.event_id}>
                                        <span className="font-mono-code">#{r.event_id}</span>{" "}
                                        {r.event_type === "TRANSFER_IN" ? "credit" : "debit"} of{" "}
                                        {formatUnits(r.quantity, 4)} on {r.trade_date} ·{" "}
                                        {r.account_label}
                                        {Number(r.remainder) > 0
                                          ? ` · ${formatUnits(r.remainder, 4)} units stay unsettled`
                                          : ""}
                                      </li>
                                    ))}
                                  </ul>
                                </Callout>
                              )}

                              <div className="border border-rule rounded-box overflow-x-auto max-h-85" tabIndex={0}>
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
                                              tone={
                                                alreadyCounted
                                                  ? "neutral"
                                                  : d.status === "new"
                                                  ? "gain"
                                                  : d.status === "settles"
                                                  ? "accent"
                                                  : d.status === "conflict" ||
                                                      d.status === "question" ||
                                                      d.status === "problem"
                                                  ? d.skipped_before
                                                    ? "neutral"
                                                    : "warning"
                                                  : "neutral"
                                              }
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
                                          <td className="font-mono-figure text-sm whitespace-nowrap">
                                            {d.trade_date}
                                          </td>
                                          <td>{eventTypeLabel(d.event_type)}</td>
                                          <td className="font-semibold">
                                            {d.instrument_name}
                                            {d.fd_reference_masked && !privacy && (
                                              <div className="text-ink-muted">FD {d.fd_reference_masked}</div>
                                            )}
                                          </td>
                                          <td className="text-sm text-ink-muted">
                                            {d.account_label}
                                          </td>
                                          <td className="num">
                                            {hidesEventUnitsAndPrice(d) ? "—" : formatUnits(d.quantity, 4)}
                                          </td>
                                          <td className="num">
                                            {alreadyCounted ? (
                                              <span className="text-ink-muted">—</span>
                                            ) : (
                                              <div className="inline-flex flex-col items-end gap-0.5">
                                                <Money
                                                  value={d.amount}
                                                  privacy={privacy}
                                                  decimals={2}
                                                  currency={d.currency}
                                                />
                                                {d.currency && d.currency !== "INR" && (
                                                  <span className="text-2xs text-ink-muted whitespace-nowrap">
                                                    {d.inr_amount !== null &&
                                                    d.inr_amount !== undefined &&
                                                    d.fx_rate &&
                                                    d.fx_date ? (
                                                      <>
                                                        <Money
                                                          value={d.inr_amount}
                                                          privacy={privacy}
                                                          decimals={2}
                                                          currency="INR"
                                                        />{" "}
                                                        (@ ₹{Number(d.fx_rate).toFixed(2)}, {d.fx_date})
                                                      </>
                                                    ) : d.fx_not_fetched ? (
                                                      "Rate not fetched yet"
                                                    ) : d.fx_missing_date ? (
                                                      `No rate for ${d.fx_missing_date}`
                                                    ) : null}
                                                  </span>
                                                )}
                                                {d.foreign_tax_withheld && (
                                                  <span className="text-2xs text-ink-muted whitespace-nowrap">
                                                    Tax withheld:{" "}
                                                    <Money
                                                      value={d.foreign_tax_withheld}
                                                      privacy={privacy}
                                                      decimals={2}
                                                      currency={d.currency}
                                                    />
                                                    {d.dividend_tax_country
                                                      ? ` (${d.dividend_tax_country})`
                                                      : ""}
                                                  </span>
                                                )}
                                              </div>
                                            )}
                                          </td>
                                          <td className="text-sm text-ink-muted">
                                            <div>{privacy ? maskInrText(d.reason) : d.reason}</div>
                                            {d.status === "conflict" && !prev.already_imported && (
                                              <div className="mt-1">
                                                <Select
                                                  label={`Conflict resolution for row ${rowIdx}`}
                                                  size="sm"
                                                  disabled={commitBusy}
                                                  value={item.conflictResolutions[rowIdx] || "skip"}
                                                  onValueChange={(value) =>
                                                    setAnswers(item.id, {
                                                      conflictResolutions: { [rowIdx]: value },
                                                    })
                                                  }
                                                  options={[
                                                    {
                                                      value: "skip",
                                                      label: d.skipped_before
                                                        ? "Skip again (keep existing)"
                                                        : "Skip (keep existing)",
                                                    },
                                                    { value: "keep_both", label: "Keep both" },
                                                    ...(d.conflicting_event_id !== null &&
                                                    d.conflicting_event_id !== undefined
                                                      ? [
                                                          {
                                                            value: "replace_existing",
                                                            label: `Replace existing (#${d.conflicting_event_id})`,
                                                          },
                                                        ]
                                                      : []),
                                                  ]}
                                                />
                                              </div>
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
  );
};
