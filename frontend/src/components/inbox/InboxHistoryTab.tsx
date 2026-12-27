import { RotateCcw } from "../ui/icons";
import React, { useState } from "react";
import { formatIst } from "../../lib/istDate";
import { ApiError } from "../../lib/api";
import {
  hasUnfinishedPreview,
  type ImportFileDto,
  type LostEditDetail,
  type UndoResult,
} from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { sourceKindLabel } from "../../lib/sourceLabels";
import { maskPanText } from "../../lib/pan";
import { screenText } from "../../lib/privacy";
import { Badge, Button, Callout, Card, Input } from "../ui";

function isPasswordRequired(err: unknown): boolean {
  return (
    err instanceof ApiError &&
    err.status === 400 &&
    /password/i.test(err.message)
  );
}

export const InboxHistoryTab: React.FC<{
  s: InboxImportState;
  imports: ImportFileDto[];
  privacy: boolean;
  onEditsLostByReverse: (importId: number) => Promise<LostEditDetail[]>;
  onReverseImport: (importId: number) => Promise<UndoResult>;
  onShowUpload?: () => void;
}> = ({ s, imports, privacy, onEditsLostByReverse, onReverseImport, onShowUpload }) => {
  const {
    error,
    setError,
    undoResult,
    setUndoResult,
    startReread,
  } = s;
  const [rereadPromptId, setRereadPromptId] = useState<number | null>(null);
  const [rereadPassword, setRereadPassword] = useState("");
  const [rereadBusy, setRereadBusy] = useState(false);
  const [replaceWaitingFor, setReplaceWaitingFor] = useState<number | null>(null);
  const [confirmReverseId, setConfirmReverseId] = useState<number | null>(null);
  const [checkingId, setCheckingId] = useState<number | null>(null);
  const [lostEdits, setLostEdits] = useState<LostEditDetail[]>([]);
  const [showNotAddedId, setShowNotAddedId] = useState<number | null>(null);

  const askToReverse = async (impId: number) => {
    setError(null);
    setCheckingId(impId);
    try {
      setLostEdits(await onEditsLostByReverse(impId));
      setConfirmReverseId(impId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not check what reversing would change");
    } finally {
      setCheckingId(null);
    }
  };

  const doReread = async (impId: number, password?: string) => {
    setError(null);
    setReplaceWaitingFor(null);
    setRereadBusy(true);
    try {
      await startReread(impId, password);
      setRereadPromptId(null);
      setRereadPassword("");
      onShowUpload?.();
    } catch (err) {
      if (isPasswordRequired(err)) {
        setRereadPromptId(impId);
      } else {
        setError(err instanceof Error ? err.message : "Could not read the saved file again");
      }
    } finally {
      setRereadBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      {error && <Callout tone="error" className="wrap-anywhere">{error}</Callout>}
      {undoResult && (
        <div role="status">
          <Callout tone="warning">
          <div className="space-y-2">
          <p className="font-semibold">
            The import was undone: {undoResult.reversed_events} event
            {undoResult.reversed_events === 1 ? "" : "s"} reversed, {undoResult.restored_events} event
            {undoResult.restored_events === 1 ? "" : "s"} restored.
          </p>
          <p className="text-ink-muted">
            Undo reverses only the import's ledger rows. People, accounts and instruments created
            by the import stay.
          </p>
          {undoResult.decisions.length > 0 ? (
            <>
              <p className="font-semibold">
                {undoResult.decisions.length === 1
                  ? "One thing was decided for you, because nobody was asked about it:"
                  : `${undoResult.decisions.length} things were decided for you, because nobody was asked about them:`}
              </p>
              <ul className="space-y-2">
                {undoResult.decisions.map((d, i) => (
                  <li key={`${d.import_file_id}-${i}`} className="break-words">
                    <span>{screenText(d.what_was_done, privacy)}</span>{" "}
                    <span className="text-ink-muted">{screenText(d.if_wrong, privacy)}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="text-ink-muted">No other decisions were needed.</p>
          )}
          <Button variant="secondary" size="sm" onClick={() => setUndoResult(null)}>
            Dismiss
          </Button>
          </div>
          </Callout>
        </div>
      )}
      {imports.length === 0 ? (
        <Card className="p-5 text-center text-base text-ink-muted leading-relaxed">
          No statements imported yet. Import a CAS PDF or broker tradebook above and it will be
          listed here with what it added and an option to reverse it.
        </Card>
      ) : (
        <Card className="overflow-x-auto" tabIndex={0}>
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
              {imports.map((imp) => {
                const notAdded = imp.rows_not_added;
                return (
                <React.Fragment key={imp.id}>
                <tr>
                  <td className="font-mono-figure">#{imp.id}</td>
                  <td className="font-semibold">
                    <div className="flex flex-wrap items-center gap-1.5 min-w-40 max-w-80 whitespace-normal">
                      <span className="wrap-anywhere">{maskPanText(imp.filename)}</span>
                      {imp.auto_applied && (
                        <Badge tone="gain">
                          Auto-applied{imp.producer_label ? ` · ${imp.producer_label}` : ""}
                        </Badge>
                      )}
                      {imp.transcribed_by_agent && <Badge tone="warning">Transcribed by an agent</Badge>}
                      {notAdded.length > 0 && (
                        <Button
                          variant="link"
                          size="sm"
                          aria-expanded={showNotAddedId === imp.id}
                          onClick={() =>
                            setShowNotAddedId(showNotAddedId === imp.id ? null : imp.id)
                          }
                        >
                          {notAdded.length === 1 ? "1 row" : `${notAdded.length} rows`} not added
                        </Button>
                      )}
                    </div>
                  </td>
                  <td>{sourceKindLabel(imp.source_kind)}</td>
                  <td className="font-mono-figure text-sm">
                    {formatIst(imp.imported_at)}
                  </td>
                  <td className="num">{imp.event_count}</td>
                  <td>
                    <Badge tone={imp.status === "committed" ? "gain" : "neutral"}>
                      {imp.status}
                    </Badge>
                  </td>
                  <td>
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {imp.status === "committed" &&
                          (confirmReverseId === imp.id ? (
                            <span className="inline-flex items-center gap-1.5 text-xs">
                              <Button
                                variant="danger"
                                size="sm"
                                onClick={async () => {
                                  setError(null);
                                  setUndoResult(null);
                                  try {
                                    setUndoResult(await onReverseImport(imp.id));
                                  } catch (err) {
                                    setError(
                                      err instanceof Error ? err.message : "Failed to reverse import"
                                    );
                                  } finally {
                                    setConfirmReverseId(null);
                                  }
                                }}
                              >
                                Reverse import
                              </Button>
                              <Button
                                variant="secondary"
                                size="sm"
                                onClick={() => setConfirmReverseId(null)}
                              >
                                Cancel
                              </Button>
                            </span>
                          ) : (
                            <Button
                              variant="ghost"
                              size="sm"
                              icon={<RotateCcw />}
                              disabled={checkingId !== null}
                              onClick={() => void askToReverse(imp.id)}
                            >
                              {checkingId === imp.id ? "Checking…" : "Reverse"}
                            </Button>
                          ))}
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={rereadBusy}
                          onClick={() => {
                            if (hasUnfinishedPreview(s.batchItems)) setReplaceWaitingFor(imp.id);
                            else void doReread(imp.id);
                          }}
                        >
                          Read this file again
                        </Button>
                      </div>
                      {replaceWaitingFor === imp.id && (
                        <div
                          role="alert"
                          className="p-2 rounded-box border border-warning bg-warning-soft text-xs space-y-1 whitespace-normal"
                        >
                          <div>
                            The files you are reviewing in Import are not added yet. This file would
                            replace them.
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Button size="sm" onClick={() => void doReread(imp.id)}>
                              Replace them
                            </Button>
                            <Button size="sm" onClick={() => setReplaceWaitingFor(null)}>
                              Cancel
                            </Button>
                          </div>
                        </div>
                      )}
                      {rereadPromptId === imp.id && (
                        <div className="p-2 rounded-box border border-warning bg-warning-soft text-xs space-y-1">
                          <div>This PDF is locked. Enter its password to read it again.</div>
                          <div className="flex items-center gap-1.5">
                            <div className="w-36 shrink-0">
                              <Input
                                type="password"
                                size="sm"
                                aria-label={`PDF password for ${maskPanText(imp.filename)}`}
                                value={rereadPassword}
                                onChange={(e) => setRereadPassword(e.target.value)}
                              />
                            </div>
                            <Button
                              variant="primary"
                              size="sm"
                              disabled={rereadBusy}
                              onClick={() => void doReread(imp.id, rereadPassword)}
                            >
                              Read with password
                            </Button>
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => {
                                setRereadPromptId(null);
                                setRereadPassword("");
                              }}
                            >
                              Cancel
                            </Button>
                          </div>
                        </div>
                      )}
                    </div>
                  </td>
                </tr>
                {showNotAddedId === imp.id && (
                  <tr>
                    <td colSpan={7} className="whitespace-normal">
                      <ul
                        aria-label={`Rows not added from ${maskPanText(imp.filename)}`}
                        className="sticky left-3 list-disc pl-5 space-y-1 max-w-[min(48rem,calc(100vw-60px))] wrap-anywhere"
                      >
                        {notAdded.map((text, idx) => (
                          <li key={idx}>{screenText(text, privacy)}</li>
                        ))}
                      </ul>
                    </td>
                  </tr>
                )}
                {confirmReverseId === imp.id && lostEdits.length > 0 && (
                  <tr>
                    <td colSpan={7} className="whitespace-normal">
                      <div role="alert">
                        <Callout tone="warning" title="These changes you made by hand will be lost:">
                          <ul className="list-disc pl-5 space-y-0.5">
                            {lostEdits.map((edit, idx) => (
                              <li key={idx}>{screenText(edit.message, privacy)}</li>
                            ))}
                          </ul>
                        </Callout>
                      </div>
                    </td>
                  </tr>
                )}
                </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  );
};
