import React, { useCallback, useEffect, useState } from "react";
import { apiJson } from "../../lib/api";
import type { SavedColumnMapping } from "../../lib/inbox";
import { formatIstDate } from "../../lib/istDate";
import { Button } from "../ui/Button";
import { TrashIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

/** Saved column mappings (issue #40): the next file with those columns uses them. */
export const SavedColumnMappingsCard: React.FC<{ onMessage?: (message: string) => void }> = ({
  onMessage,
}) => {
  const [items, setItems] = useState<SavedColumnMapping[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async () => {
    try {
      const rows = await apiJson<SavedColumnMapping[]>("/api/imports/mapping/saved");
      setItems(rows);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load saved mappings");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const remove = async (id: number) => {
    setBusyId(id);
    setError(null);
    try {
      await apiJson(`/api/imports/mapping/saved/${id}`, { method: "DELETE" });
      await load();
      onMessage?.("Saved column mapping deleted.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete the saved mapping");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="cv-card p-5 space-y-3">
      <div>
        <h2 className="text-md font-medium">Saved Column Mappings</h2>
        <p className="max-w-prose text-xs text-ink-muted mt-0.5">
          Mappings saved when a CSV or Excel file is imported with “Match the columns yourself”.
          A later file with the same columns in the same order offers the saved mapping. Delete one
          to ask for its columns and answers again.
        </p>
      </div>
      {error && (
        <div role="alert" className="text-xs text-error">
          {error}
        </div>
      )}
      <ScrollArea label="Saved column mappings">
        <table className="cv-ledger-table">
          <thead>
            <tr>
              <th>Columns</th>
              <th>File</th>
              <th>Holdings</th>
              <th>Saved</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {!loaded ? (
              <tr>
                <td colSpan={5} className="text-center py-4 text-ink-muted">
                  Loading saved mappings…
                </td>
              </tr>
            ) : items.length === 0 ? (
              <tr>
                <td colSpan={5} className="text-center py-4 text-ink-muted">
                  No saved column mappings yet.
                </td>
              </tr>
            ) : (
              items.map((item) => (
                <tr key={item.id}>
                  <td className="whitespace-normal text-xs">{item.columns.join(", ")}</td>
                  <td>{item.file_kind === "excel" ? "Excel" : "CSV"}</td>
                  <td>
                    {item.kind === "mutual_fund"
                      ? "Mutual funds"
                      : item.kind === "shares_etf"
                      ? "Shares or ETFs"
                      : "—"}
                  </td>
                  <td className="font-mono text-xs">
                    {formatIstDate(item.created_at)}
                  </td>
                  <td>
                    <Button
                      disabled={busyId === item.id}
                      onClick={() => void remove(item.id)}
                      aria-label={`Delete saved mapping for ${item.columns.join(", ")}`}
                      variant="secondary"
                      size="sm"
                    >
                      <TrashIcon className="w-3 h-3" />
                      <span>{busyId === item.id ? "Deleting…" : "Delete"}</span>
                    </Button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </ScrollArea>
    </div>
  );
};
