import React from "react";
import type { components } from "../../api/schema";
import { Button } from "../ui/Button";
import { AlertIcon, ChevronDownIcon, ChevronRightIcon, TrashIcon } from "../ui/icons";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

export const HoldingDetailDangerZone: React.FC<{
  detail: HoldingDetailResponse;
  selectedPan?: string;
  dangerOpen: boolean;
  setDangerOpen: React.Dispatch<React.SetStateAction<boolean>>;
  removeConfirmOpen: boolean;
  setRemoveConfirmOpen: React.Dispatch<React.SetStateAction<boolean>>;
  ignoreOnImport: boolean;
  setIgnoreOnImport: React.Dispatch<React.SetStateAction<boolean>>;
  mutBusy: boolean;
  setMutBusy: React.Dispatch<React.SetStateAction<boolean>>;
  setMutErr: React.Dispatch<React.SetStateAction<string | null>>;
  onRemoveInstrument: (instrumentId: number, ignoreFutureImports: boolean) => Promise<void>;
}> = ({
  detail,
  selectedPan,
  dangerOpen,
  setDangerOpen,
  removeConfirmOpen,
  setRemoveConfirmOpen,
  ignoreOnImport,
  setIgnoreOnImport,
  mutBusy,
  setMutBusy,
  setMutErr,
  onRemoveInstrument,
}) => (
  <>
          {/* Collapsible Danger Zone */}
          <div className="pt-2 border-t border-rule space-y-2">
            <button
              type="button"
              onClick={() => setDangerOpen((v) => !v)}
              className="flex items-center gap-1.5 text-xs font-medium text-ink-muted hover:text-loss"
            >
              {dangerOpen ? (
                <ChevronDownIcon className="w-3.5 h-3.5" />
              ) : (
                <ChevronRightIcon className="w-3.5 h-3.5" />
              )}
              <span>Danger zone · Remove holding</span>
            </button>

            {dangerOpen &&
              (!removeConfirmOpen ? (
                <Button
                  onClick={() => setRemoveConfirmOpen(true)}
                  variant="dangerOutline"
                  size="sm"
                  className="w-full"
                >
                  <TrashIcon className="w-3.5 h-3.5" />
                  <span>Remove holding &amp; all transactions</span>
                </Button>
              ) : (
                <div className="p-2.5 rounded-md border border-loss bg-loss-soft space-y-2 text-xs">
                  <div className="font-medium flex items-center gap-1.5 text-loss">
                    <AlertIcon className="w-3.5 h-3.5 shrink-0" />
                    <span>
                      Remove all {detail.events.length} transaction
                      {detail.events.length === 1 ? "" : "s"} for {detail.holding.name}?
                    </span>
                  </div>
                  <p className="max-w-prose text-2xs text-ink-muted">
                    Clears this holding{selectedPan ? " for the PAN in scope" : ""} from
                    calculations and reconciliation snapshots. The old row stays in your history
                    and a correcting entry is added instead of overwriting it.
                  </p>
                  {detail.events.some((e) => e.nps_scheme_change) && (
                    <p className="text-2xs font-medium text-warning">
                      This includes an NPS scheme change: every leg of that change (including its
                      rows on the other scheme) is reversed together.
                    </p>
                  )}
                  <label className="flex items-center gap-1.5 text-2xs">
                    <input
                      type="checkbox"
                      checked={ignoreOnImport}
                      onChange={(e) => setIgnoreOnImport(e.target.checked)}
                    />
                    <span>Ignore in future CAS / broker imports</span>
                  </label>
                  <p className="max-w-prose text-xs text-ink-muted leading-snug">
                    {ignoreOnImport
                      ? "Future imports will skip this holding. To get it back, restore it in Settings → System & Backups → Ignored Instruments, then undo every import that holds these rows (Inbox → Import history) and import the files again, or enter the transactions by hand. A holding entered by hand has no import to undo."
                      : "Importing the same file again will say Already imported; these rows do not come back. To get them back, undo every import that holds these rows (Inbox → Import history) and import the files again, or enter the transactions by hand. A holding entered by hand has no import to undo."}
                  </p>
                  <div className="flex items-center gap-2">
                    <Button
                      disabled={mutBusy}
                      onClick={async () => {
                        setMutBusy(true);
                        setMutErr(null);
                        try {
                          await onRemoveInstrument(detail.holding.instrument_id, ignoreOnImport);
                          setRemoveConfirmOpen(false);
                        } catch (err) {
                          setMutErr(
                            err instanceof Error ? err.message : "Failed to remove holding"
                          );
                        } finally {
                          setMutBusy(false);
                        }
                      }}
                      variant="danger"
                      size="sm"
                    >
                      {mutBusy ? "Removing…" : `Remove all ${detail.events.length}`}
                    </Button>
                    <Button
                      onClick={() => setRemoveConfirmOpen(false)}
                      variant="secondary"
                      size="xs"
                    >
                      Cancel
                    </Button>
                  </div>
                </div>
              ))}
          </div>
  </>
  );
