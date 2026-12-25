import { RotateCcw } from "../ui/icons";
import React, { useState } from "react";
import type { components } from "../../api/schema";
import { Button, Card } from "../ui";
import { SettingsThemeCard } from "./SettingsThemeCard";

type SettingsSummaryResponse = components["schemas"]["SettingsSummaryResponse"];

export const SettingsGeneralTab: React.FC<{
  summary: SettingsSummaryResponse | null;
  onResetNotes: () => Promise<void>;
  setErrMsg: React.Dispatch<React.SetStateAction<string | null>>;
  setStatusMsg: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({ summary, onResetNotes, setErrMsg, setStatusMsg }) => {
  const [restoringNotes, setRestoringNotes] = useState(false);
  const dismissedCount = summary ? summary.dismissed_notes_count : null;
  const countLabel = dismissedCount === null ? "—" : String(dismissedCount);
  const noNotesToRestore = dismissedCount === null || dismissedCount === 0;

  return (
    <div className="space-y-4">
      <SettingsThemeCard />

      <Card className="p-5 space-y-3">
        <div>
          <h2 className="text-lg font-semibold">Margin notes</h2>
          <p className="text-sm text-ink-muted mt-0.5">
            Notes you dismissed or snoozed on Summary stay hidden until you restore them.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            icon={<RotateCcw />}
            disabled={noNotesToRestore}
            loading={restoringNotes}
            onClick={async () => {
              setRestoringNotes(true);
              setErrMsg(null);
              setStatusMsg(null);
              try {
                await onResetNotes();
                setStatusMsg("Dismissed/snoozed margin notes restored.");
              } catch (err) {
                setErrMsg(err instanceof Error ? err.message : "Failed to restore notes");
              } finally {
                setRestoringNotes(false);
              }
            }}
          >
            Restore margin notes ({countLabel})
          </Button>
          {dismissedCount === 0 && (
            <span className="text-sm text-ink-muted">No dismissed or snoozed notes.</span>
          )}
        </div>
      </Card>
    </div>
  );
};
