import { Trash2 } from "../ui/icons";
import React from "react";
import { ApiError } from "../../lib/api";
import { EmptyState } from "../common/EmptyState";
import { LedgerTable } from "../common/LedgerTable";
import { HoldingsEventEditForm } from "./HoldingsEventEditForm";
import type { HoldingsEventsState } from "../../hooks/useHoldingsEvents";
import type { EventEditPayload } from "../../lib/eventEdit";
import { Button, Callout, SegmentedControl, Spinner } from "../ui";

export const HoldingsEventsTab: React.FC<{
  ev: HoldingsEventsState;
  loaded: number;
  total: number;
  loadError: string | null;
  onRetryLoad: () => void;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onSelectInstrument: (id: number | null) => void;
  onBulkDeleteEvents: (eventIds: number[], confirmShortfall?: boolean) => Promise<void>;
}> = ({ ev, loaded, total, loadError, onRetryLoad, onEditEvent, onSelectInstrument, onBulkDeleteEvents }) => {
  const {
    evFilter,
    setEvFilter,
    selectedEventIds,
    setSelectedEventIds,
    confirmBulkDelete,
    setConfirmBulkDelete,
    actionBusy,
    setActionBusy,
    setActionErr,
    setActionMsg,
    setDeleteShortfall,
    allEvents,
    filteredEvents,
    eventColumns,
    selectedHasSchemeChange,
    selectedLinkedCoverCount,
    confirmDeleteEvId,
    setConfirmDeleteEvId,
    onDeleteEvent,
  } = ev;
  if (ev.evFilter === "all" && filteredEvents.length === 0) {
    return (
      <EmptyState title="No transactions yet">
        <p>
          Imported statements and manual entries will be listed here as buys, sells, dividends,
          interest, contributions and transfers, with their dates, amounts and quality checks.
        </p>
        <p className="mt-2">
          Import a statement or add a transaction from Holdings to get started.
        </p>
      </EmptyState>
    );
  }

  return (
    <div className="space-y-3">
      <HoldingsEventEditForm ev={ev} onEditEvent={onEditEvent} />
      {loadError ? (
        <Callout
          tone="error"
          title={
            loaded < total
              ? `Only the newest ${loaded.toLocaleString("en-IN")} of ${total.toLocaleString("en-IN")} transactions are shown`
              : "This list may be out of date"
          }
          action={
            <Button size="sm" onClick={onRetryLoad}>
              Try again
            </Button>
          }
        >
          {loadError}
        </Callout>
      ) : (
        loaded < total && (
          <p role="status" className="text-sm text-ink-muted flex items-center gap-2">
            <Spinner className="size-3 text-accent" />
            Newest {loaded.toLocaleString("en-IN")} of {total.toLocaleString("en-IN")}{" "}
            transactions. Loading the rest…
          </p>
        )
      )}
          <LedgerTable
            data={filteredEvents}
            columns={eventColumns}
            emptyMessage={
              evFilter === "all"
                ? "No transactions yet. Imported statements and manual entries will be listed here as buys, sells, dividends and contributions."
                : "No transactions match this filter."
            }
            getRowId={(r) => r.id}
            rowsAtOnce={500}
            numericColumnIds={["quantity", "price", "amount"]}
            onRowClick={(e) => onSelectInstrument(e.instrument_id)}
            isRowExpanded={(r) => confirmDeleteEvId === r.id}
            renderExpandedRow={(evRow) => (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-semibold text-ink">
                  {evRow.nps_scheme_change
                    ? "Delete the whole NPS scheme change (all its rows)?"
                    : evRow.event_type === "RSU_VEST" &&
                      evRow.rsu_vest_key &&
                      !allEvents.some(
                        (other) =>
                          other.id !== evRow.id &&
                          other.event_type === "RSU_VEST" &&
                          other.instrument_id === evRow.instrument_id &&
                          (other.owner_pan ?? "") === (evRow.owner_pan ?? "") &&
                          other.rsu_vest_key === evRow.rsu_vest_key
                      ) &&
                      allEvents.some(
                        (other) =>
                          other.event_type === "SELL" &&
                          other.instrument_id === evRow.instrument_id &&
                          (other.owner_pan ?? "") === (evRow.owner_pan ?? "") &&
                          other.linked_vest_key === evRow.rsu_vest_key
                      )
                    ? "Delete this RSU vest and its linked cover sales?"
                    : "Delete this transaction?"}
                </span>
                <Button
                  variant="danger"
                  size="sm"
                  disabled={actionBusy}
                  onClick={async () => {
                    setActionBusy(true);
                    setActionErr(null);
                    setDeleteShortfall(null);
                    try {
                      await onDeleteEvent(evRow.id);
                      setConfirmDeleteEvId(null);
                      setSelectedEventIds((prev) => {
                        const next = new Set(prev);
                        next.delete(evRow.id);
                        return next;
                      });
                      setActionMsg(
                        evRow.nps_scheme_change
                          ? "Deleted the whole NPS scheme change (all its rows)."
                          : `Deleted transaction #${evRow.id}.`
                      );
                    } catch (err) {
                      if (
                        err instanceof ApiError &&
                        err.status === 409 &&
                        err.shortfalls.length > 0
                      ) {
                        setConfirmDeleteEvId(null);
                        setDeleteShortfall({
                          shortfalls: err.shortfalls,
                          message: err.message,
                          eventId: evRow.id,
                        });
                      } else {
                        setActionErr(
                          err instanceof Error ? err.message : "Failed to delete transaction"
                        );
                      }
                    } finally {
                      setActionBusy(false);
                    }
                  }}
                >
                  {actionBusy ? "Deleting…" : "Confirm"}
                </Button>
                <Button size="sm" onClick={() => setConfirmDeleteEvId(null)}>
                  Cancel
                </Button>
              </div>
            )}
            renderToolbar={(filtered) => (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <SegmentedControl
                  label="Show transactions"
                  size="sm"
                  value={evFilter}
                  onValueChange={setEvFilter}
                  items={[
                    { value: "all", label: "All" },
                    { value: "buys", label: "Buys" },
                    { value: "sells", label: "Sells" },
                    { value: "income", label: "Div & Int" },
                    { value: "other", label: "PF / Other" },
                  ]}
                />

                {filtered.length > 0 && (
                  <Button
                    size="sm"
                    onClick={() => {
                      setConfirmBulkDelete(false);
                      setSelectedEventIds(new Set(filtered.map((r) => r.id)));
                    }}
                  >
                    Select all ({filtered.length})
                  </Button>
                )}
                {selectedEventIds.size > 0 && (
                  <>
                    <Button
                      size="sm"
                      onClick={() => {
                        setConfirmBulkDelete(false);
                        setSelectedEventIds(new Set());
                      }}
                    >
                      Clear
                    </Button>
                    {!confirmBulkDelete ? (
                      <Button variant="danger-quiet" size="sm" icon={<Trash2 />} onClick={() => setConfirmBulkDelete(true)}>
                        <span>
                          Delete selected ({selectedEventIds.size + selectedLinkedCoverCount})
                        </span>
                      </Button>
                    ) : (
                      <span className="inline-flex flex-wrap items-center gap-1">
                        {selectedHasSchemeChange && (
                          <span className="text-xs font-semibold text-warning">
                            Includes NPS scheme changes: all rows of each change will be deleted.
                          </span>
                        )}
                        {selectedLinkedCoverCount > 0 && (
                          <span className="text-xs font-semibold text-warning">
                            Also deletes {selectedLinkedCoverCount} linked cover sale
                            {selectedLinkedCoverCount === 1 ? "" : "s"}.
                          </span>
                        )}
                        <Button
                          variant="danger"
                          size="sm"
                          disabled={actionBusy}
                          onClick={async () => {
                            setActionBusy(true);
                            setActionErr(null);
                            setDeleteShortfall(null);
                            try {
                              const ids = Array.from(selectedEventIds);
                              await onBulkDeleteEvents(ids);
                              setSelectedEventIds(new Set());
                              setConfirmBulkDelete(false);
                              setActionMsg(
                                selectedHasSchemeChange
                                  ? "Deleted the selected transactions, including every row of each NPS scheme change."
                                  : selectedLinkedCoverCount > 0
                                  ? `Deleted ${ids.length} selected transaction(s) and ${selectedLinkedCoverCount} linked cover sale(s).`
                                  : `Deleted ${ids.length} selected transaction(s).`
                              );
                            } catch (err) {
                              if (
                                err instanceof ApiError &&
                                err.status === 409 &&
                                err.shortfalls.length > 0
                              ) {
                                setConfirmBulkDelete(false);
                                setDeleteShortfall({
                                  shortfalls: err.shortfalls,
                                  message: err.message,
                                  eventIds: Array.from(selectedEventIds),
                                });
                              } else {
                                setActionErr(
                                  err instanceof Error
                                    ? err.message
                                    : "Failed to delete selected transactions"
                                );
                              }
                            } finally {
                              setActionBusy(false);
                            }
                          }}
                        >
                          {actionBusy ? "Deleting…" : `Confirm delete (${selectedEventIds.size})`}
                        </Button>
                        <Button size="sm" onClick={() => setConfirmBulkDelete(false)}>
                          Cancel
                        </Button>
                      </span>
                    )}
                  </>
                )}
              </div>
            )}
          />
    </div>
  );
};
