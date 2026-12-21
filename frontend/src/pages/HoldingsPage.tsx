import React, { useMemo, useState } from "react";
import type { components } from "../api/schema";
import { HoldingsEventsTab } from "../components/holdings/HoldingsEventsTab";
import { HoldingsLotsTab } from "../components/holdings/HoldingsLotsTab";
import { HoldingsPositionsTab, type PosFilter } from "../components/holdings/HoldingsPositionsTab";
import { useHoldingsEvents } from "../hooks/useHoldingsEvents";
import { ShortfallNotice } from "../components/common/ShortfallNotice";
import type { EventEditPayload } from "../lib/eventEdit";
import NpsPanel from "../components/nps/NpsPanel";
import { Button, ButtonLink } from "../components/ui/Button";
import { SegmentedControl } from "../components/ui/SegmentedControl";
import { DownloadIcon, PlusIcon, UploadIcon } from "../components/ui/icons";

type RecentEventDto = components["schemas"]["RecentEventDto"];
type LotDto = components["schemas"]["LotDto"];
type HoldingDto = components["schemas"]["HoldingDto"];
type UnmatchedSaleDto = components["schemas"]["UnmatchedSaleDto"];
type HoldingsSummaryResponse = components["schemas"]["HoldingsSummaryResponse"];
type AccountDto = components["schemas"]["AccountDto"];

export interface HoldingsPageProps {
  holdings: HoldingDto[];
  lots: LotDto[];
  events: RecentEventDto[];
  unmatchedSales: UnmatchedSaleDto[];
  selectedPan?: string;
  selectedInstrumentId?: number | null;
  bucket?: string;
  privacy: boolean;
  sampleMode?: boolean;
  onSelectInstrument: (id: number | null) => void;
  onOpenManualPanel: () => void;
  onOpenInbox: () => void;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onDeleteEvent: (eventId: number, confirmShortfall?: boolean) => Promise<void>;
  onBulkDeleteEvents: (eventIds: number[], confirmShortfall?: boolean) => Promise<void>;
  onRemoveInstrument: (instrumentId: number, ignoreFutureImports: boolean) => Promise<void>;
  summary?: HoldingsSummaryResponse | null;
  accounts?: AccountDto[];
  onDataChanged?: () => Promise<void>;
  notice?: string | null;
}

export const HoldingsPage: React.FC<HoldingsPageProps> = ({
  holdings,
  lots,
  events,
  unmatchedSales,
  selectedPan,
  selectedInstrumentId = null,
  bucket = "all",
  privacy,
  sampleMode = false,
  onSelectInstrument,
  onOpenManualPanel,
  onOpenInbox,
  onEditEvent,
  onDeleteEvent,
  onBulkDeleteEvents,
  summary = null,
  accounts = [],
  onDataChanged,
  notice = null,
}) => {
  const ownerByAccount = useMemo(
    () => new Map(accounts.map((a) => [a.id, a.owner_pan])),
    [accounts]
  );
  const [subTab, setSubTab] = useState<"positions" | "lots" | "events">("positions");
  // Kept here so the chosen filter is still set after a visit to another tab.
  const [posFilter, setPosFilter] = useState<PosFilter>("all");
  const ev = useHoldingsEvents({ events, subTab, privacy, onDeleteEvent });
  const {
    actionMsg,
    actionErr,
    deleteShortfall,
    setDeleteShortfall,
    actionBusy,
    setActionBusy,
    setActionErr,
    setActionMsg,
    setSelectedEventIds,
    setConfirmBulkDelete,
  } = ev;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h1 className="text-2xl font-semibold text-ink">Holdings</h1>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            onClick={onOpenManualPanel}
            variant="primary"
            size="md"
          >
            <PlusIcon className="w-3.5 h-3.5" />
            <span>Add transaction / asset</span>
          </Button>
          <Button
            onClick={onOpenInbox}
            variant="secondary"
            size="md"
          >
            <UploadIcon className="w-3.5 h-3.5" />
            <span>Import CAS / Excel</span>
          </Button>
          <ButtonLink
            href="/api/export/ledger.zip"
            download={sampleMode ? "chavanni_sample_ledger.zip" : "chavanni_ledger.zip"}
            title="Complete importable ledger archive: portfolio, history, corporate actions, tax-class choices and settings"
            variant="secondary"
            size="md"
          >
            <DownloadIcon className="w-3.5 h-3.5" />
            <span>Full ledger archive</span>
          </ButtonLink>
          <ButtonLink
            href={
              selectedPan
                ? `/api/export/ledger.csv?pan_id=${encodeURIComponent(selectedPan)}`
                : "/api/export/ledger.csv"
            }
            download={sampleMode ? "chavanni_sample_ledger.csv" : "chavanni_ledger.csv"}
            title="Current ledger events as CSV"
            variant="secondary"
            size="md"
          >
            <DownloadIcon className="w-3.5 h-3.5" />
            <span>Export CSV</span>
          </ButtonLink>
        </div>
      </div>

      <SegmentedControl
        ariaLabel="Holdings view"
        size="md"
        value={subTab}
        onChange={setSubTab}
        options={[
          { value: "positions", label: `Positions (${holdings.length})` },
          { value: "lots", label: `Open lots (${lots.length})` },
          { value: "events", label: `Ledger events (${events.length})` },
        ]}
      />

      {notice && (
        <div
          role="status"
          className="p-2.5 rounded-md border border-gain bg-gain-soft text-gain text-sm font-medium"
        >
          {notice}
        </div>
      )}
      {actionMsg && (
        <div
          role="status"
          className="p-2.5 rounded-md border border-gain bg-gain-soft text-gain text-sm font-medium"
        >
          {actionMsg}
        </div>
      )}
      {actionErr && (
        <div
          role="alert"
          className="p-2.5 rounded-md border border-error bg-error-soft text-error text-sm"
        >
          {actionErr}
        </div>
      )}
      {deleteShortfall && (
        <ShortfallNotice
          shortfalls={deleteShortfall.shortfalls}
          message={deleteShortfall.message}
          busy={actionBusy}
          confirmLabel="Delete anyway"
          onConfirm={async () => {
            setActionBusy(true);
            setActionErr(null);
            try {
              if (deleteShortfall.eventId !== undefined) {
                await onDeleteEvent(deleteShortfall.eventId, true);
                setSelectedEventIds((prev) => {
                  const next = new Set(prev);
                  next.delete(deleteShortfall.eventId as number);
                  return next;
                });
                setActionMsg(`Deleted transaction #${deleteShortfall.eventId}.`);
              } else {
                const ids = deleteShortfall.eventIds ?? [];
                await onBulkDeleteEvents(ids, true);
                setSelectedEventIds(new Set());
                setConfirmBulkDelete(false);
                setActionMsg(`Deleted ${ids.length} selected transaction(s).`);
              }
              setDeleteShortfall(null);
            } catch (err) {
              setActionErr(
                err instanceof Error ? err.message : "Failed to delete transaction"
              );
            } finally {
              setActionBusy(false);
            }
          }}
          onCancel={() => setDeleteShortfall(null)}
        />
      )}

      {subTab === "positions" && (
        <HoldingsPositionsTab
          holdings={holdings}
          unmatchedSales={unmatchedSales}
          selectedInstrumentId={selectedInstrumentId}
          privacy={privacy}
          onSelectInstrument={onSelectInstrument}
          posFilter={posFilter}
          onPosFilter={setPosFilter}
          summary={summary}
          ownerByAccount={ownerByAccount}
        />
      )}

      {subTab === "lots" && (
        <HoldingsLotsTab lots={lots} privacy={privacy} onSelectInstrument={onSelectInstrument} />
      )}

      {subTab === "events" && (
        <HoldingsEventsTab
          ev={ev}
          onEditEvent={onEditEvent}
          onSelectInstrument={onSelectInstrument}
          onBulkDeleteEvents={onBulkDeleteEvents}
        />
      )}

      {/* Loads on its own, so it sits below the table rather than pushing it down when it arrives. */}
      {(bucket === "all" || bucket === "nps") && (
        <NpsPanel privacy={privacy} selectedPan={selectedPan} onChanged={onDataChanged} />
      )}
    </div>
  );
};
