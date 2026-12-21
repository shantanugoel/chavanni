import React, { useState } from "react";
import { formatIst } from "../../lib/istDate";
import { ApiError } from "../../lib/api";
import type { ImportFileDto, UndoResult } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { InboxErrorBanner } from "./InboxErrorBanner";
import { sourceKindLabel } from "../../lib/sourceLabels";
import { maskPanText } from "../../lib/pan";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";
import { UndoIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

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
  onReverseImport: (importId: number) => Promise<UndoResult>;
  onShowUpload?: () => void;
}> = ({ s, imports, onReverseImport, onShowUpload }) => {
  const {
    error,
    setError,
    confirmReverseId,
    setConfirmReverseId,
    undoResult,
    setUndoResult,
    startReread,
  } = s;
  const [rereadPromptId, setRereadPromptId] = useState<number | null>(null);
  const [rereadPassword, setRereadPassword] = useState("");
  const [rereadBusy, setRereadBusy] = useState(false);

  const doReread = async (impId: number, password?: string) => {
    setError(null);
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
      <InboxErrorBanner error={error} />
      {undoResult && (
        <div
          role="status"
          className="p-3 rounded-md border border-warning bg-warning-soft text-sm space-y-2"
        >
          <p className="font-medium">
            The import was undone: {undoResult.reversed_events} event
            {undoResult.reversed_events === 1 ? "" : "s"} reversed, {undoResult.restored_events} event
            {undoResult.restored_events === 1 ? "" : "s"} restored.
          </p>
          <p className="max-w-prose text-ink-muted">
            Undo reverses only the import's ledger rows. People, accounts and instruments created
            by the import stay.
          </p>
          {undoResult.decisions.length > 0 ? (
            <>
              <p className="font-medium">
                {undoResult.decisions.length === 1
                  ? "One thing was decided for you, because nobody was asked about it:"
                  : `${undoResult.decisions.length} things were decided for you, because nobody was asked about them:`}
              </p>
              <ul className="space-y-2">
                {undoResult.decisions.map((d, i) => (
                  <li key={`${d.import_file_id}-${i}`} className="break-words">
                    <span>{maskPanText(d.what_was_done)}</span>{" "}
                    <span className="text-ink-muted">{maskPanText(d.if_wrong)}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="max-w-prose text-ink-muted">No other decisions were needed.</p>
          )}
          <Button
            onClick={() => setUndoResult(null)}
            variant="secondary"
            size="xs"
          >
            Dismiss
          </Button>
        </div>
      )}
      {imports.length === 0 ? (
        <div className="cv-card p-5 text-center text-sm text-ink-muted leading-relaxed">
          No statements imported yet. Import a CAS PDF or broker tradebook above and it will be
          listed here with what it added and an option to reverse it.
        </div>
      ) : (
        <ScrollArea label="Import history" frame="card">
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
              {imports.map((imp) => (
                <tr key={imp.id}>
                  <td className="font-mono">#{imp.id}</td>
                  <td className="font-medium">{maskPanText(imp.filename)}</td>
                  <td>{sourceKindLabel(imp.source_kind)}</td>
                  <td className="font-mono text-xs">
                    {formatIst(imp.imported_at)}
                  </td>
                  <td className="num">{imp.event_count}</td>
                  <td>
                    <Badge
                      tone={imp.status === "committed"
                          ? "positive"
                          : "neutral"}
                    >
                      {imp.status}
                    </Badge>
                  </td>
                  <td>
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {imp.status === "committed" &&
                          (confirmReverseId === imp.id ? (
                            <span className="inline-flex items-center gap-1.5 text-2xs">
                              <Button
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
                                variant="danger"
                                size="xs"
                              >
                                Reverse import
                              </Button>
                              <Button
                                onClick={() => setConfirmReverseId(null)}
                                variant="secondary"
                                size="xs"
                              >
                                Cancel
                              </Button>
                            </span>
                          ) : (
                            <Button
                              onClick={() => setConfirmReverseId(imp.id)}
                              variant="secondary"
                              size="xs"
                            >
                              <UndoIcon className="w-3 h-3" />
                              <span>Reverse</span>
                            </Button>
                          ))}
                        <Button
                          disabled={rereadBusy}
                          onClick={() => void doReread(imp.id)}
                          variant="secondary"
                          size="xs"
                        >
                          Read this file again
                        </Button>
                      </div>
                      {rereadPromptId === imp.id && (
                        <div className="p-2 rounded-sm border border-warning bg-warning-soft text-2xs space-y-1">
                          <div>This PDF is locked. Enter its password to read it again.</div>
                          <div className="flex items-center gap-1.5">
                            <Input
                              type="password"
                  autoComplete="off"
                              aria-label={`PDF password for ${maskPanText(imp.filename)}`}
                              value={rereadPassword}
                              onChange={(e) => setRereadPassword(e.target.value)}
                              fieldSize="xs"
                              className="w-36"
                            />
                            <Button
                              disabled={rereadBusy}
                              onClick={() => void doReread(imp.id, rereadPassword)}
                              variant="primary"
                              size="xs"
                            >
                              Read with password
                            </Button>
                            <Button
                              onClick={() => {
                                setRereadPromptId(null);
                                setRereadPassword("");
                              }}
                              variant="secondary"
                              size="xs"
                            >
                              Cancel
                            </Button>
                          </div>
                        </div>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollArea>
      )}
    </div>
  );
};
