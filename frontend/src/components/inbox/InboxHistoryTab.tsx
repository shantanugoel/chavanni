import { RotateCcw } from "lucide-react";
import React from "react";
import { formatIst } from "../../lib/istDate";
import type { ImportFileDto, UndoDecisionDto } from "../../lib/inbox";
import type { InboxImportState } from "../../hooks/useInboxImport";
import { InboxErrorBanner } from "./InboxErrorBanner";
import { sourceKindLabel } from "../../lib/sourceLabels";

export const InboxHistoryTab: React.FC<{
  s: InboxImportState;
  imports: ImportFileDto[];
  onReverseImport: (importId: number) => Promise<UndoDecisionDto[]>;
}> = ({ s, imports, onReverseImport }) => {
  const { error, setError, confirmReverseId, setConfirmReverseId, undoDecisions, setUndoDecisions } = s;
  return (
    <div className="space-y-3">
      <InboxErrorBanner error={error} />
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
                      No statements imported yet. Import a CAS PDF or broker tradebook above and it
                      will be listed here with what it added and an option to reverse it.
                    </td>
                  </tr>
                ) : (
                  imports.map((imp) => (
                    <tr key={imp.id}>
                      <td className="font-mono-code">#{imp.id}</td>
                      <td className="font-semibold">{imp.filename}</td>
                      <td>{sourceKindLabel(imp.source_kind)}</td>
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
  );
};
