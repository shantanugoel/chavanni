import React, { useState } from "react";
import { InboxHistoryTab } from "../components/inbox/InboxHistoryTab";
import { InboxJobsTab } from "../components/inbox/InboxJobsTab";
import { InboxStaleBanner } from "../components/inbox/InboxStaleBanner";
import { InboxUploadTab } from "../components/inbox/InboxUploadTab";
import { useInboxImport } from "../hooks/useInboxImport";
import type { InboxPageProps, InboxSubTab } from "../lib/inbox";
import { SegmentedControl } from "../components/ui/SegmentedControl";

export type { InboxSubTab } from "../lib/inbox";

export const InboxPage: React.FC<InboxPageProps> = ({
  imports,
  jobs,
  pans,
  accounts,
  scheduledJobs = [],
  staleChips = [],
  activeSubTab,
  focusJob = null,
  onChangeSubTab,
  privacy,
  sampleMode = false,
  onNavigateSettings,
  onPreview,
  onRereadImport,
  onCommit,
  onBatchComplete,
  onReverseImport,
  onRunJob,
}) => {
  const s = useInboxImport({ onPreview, onRereadImport, onCommit, onBatchComplete, pans });
  const [localSubTab, setLocalSubTab] = useState<InboxSubTab>("upload");
  const subTab = activeSubTab ?? localSubTab;
  const setSubTab = (next: InboxSubTab) => {
    setLocalSubTab(next);
    onChangeSubTab?.(next);
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Imports</h1>
        <SegmentedControl
          ariaLabel="Imports view"
          size="md"
          value={subTab}
          onChange={(next) => {
            s.setError(null);
            setSubTab(next);
          }}
          options={[
            { value: "upload", label: "Import statement" },
            { value: "history", label: `Import history (${imports.length})` },
            { value: "jobs", label: "Auto-sync & backups" },
          ]}
        />
      </div>

      <InboxStaleBanner
        staleChips={staleChips}
        subTab={subTab}
        setSubTab={setSubTab}
        onRunJob={onRunJob}
        s={s}
        sampleMode={sampleMode}
      />

      {subTab === "upload" && (
        <InboxUploadTab s={s} pans={pans} accounts={accounts} privacy={privacy} />
      )}

      {subTab === "history" && (
        <InboxHistoryTab
          s={s}
          imports={imports}
          onReverseImport={onReverseImport}
          onShowUpload={() => setSubTab("upload")}
        />
      )}

      {subTab === "jobs" && (
        <InboxJobsTab
          s={s}
          jobs={jobs}
          scheduledJobs={scheduledJobs}
          sampleMode={sampleMode}
          focusJob={focusJob}
          onNavigateSettings={onNavigateSettings}
          onRunJob={onRunJob}
        />
      )}
    </div>
  );
};
