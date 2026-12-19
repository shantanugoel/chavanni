import type { components } from "../api/schema";

export type ImportPreviewResponse = components["schemas"]["ImportPreviewResponse"];
export type ImportFileDto = components["schemas"]["ImportFileDto"];
export type UndoDecisionDto = components["schemas"]["UndoDecisionDto"];
export type JobRunDto = components["schemas"]["JobRunDto"];
export type PanDto = components["schemas"]["PanDto"];
export type AccountDto = components["schemas"]["AccountDto"];
export type FreshnessChipDto = components["schemas"]["FreshnessChipDto"];
export type ScheduledJobDto = components["schemas"]["ScheduledJobDto"];

export type InboxSubTab = "upload" | "history" | "jobs";

export interface BatchItem {
  id: string;
  file: File;
  preview: ImportPreviewResponse | null;
  error: string | null;
  conflictResolutions: Record<number, string>;
  depositoryAnswers: Record<string, string>;
  commitResult: {
    inserted_events: number;
    skipped_duplicates: number;
    inserted_snapshots: number;
    settled_events?: number;
    settled_stored_rows?: number;
  } | null;
  commitError: string | null;
}

export function fileId(f: File): string {
  return `${f.name}:${f.size}:${f.lastModified}`;
}

export const JOB_LIST: Array<{ name: string; label: string; onDemand?: boolean }> = [
  { name: "sync-nav", label: "AMFI Daily NAVs (NAVAll.txt)" },
  { name: "sync-bhavcopy", label: "NSE UDiFF CM Bhavcopy" },
  {
    name: "sync-equity-metadata",
    label: "NSE Stock Sector & Market Cap",
    onDemand: true,
  },
  {
    name: "sync-historical-nav",
    label: "Bulk Historical MF NAVs + 2018 FMV",
    onDemand: true,
  },
  {
    name: "sync-historical-equity",
    label: "Historical Stock & ETF Prices",
    onDemand: true,
  },
  { name: "sync-mf-portfolios", label: "MF Monthly Holdings (Look-through)" },
  { name: "sync-benchmark", label: "Nifty 50 Benchmark Index" },
  { name: "backup", label: "Daily database backup & check" },
];

export type DiffFilter =
  | "all"
  | "new"
  | "already_counted"
  | "settles"
  | "question"
  | "conflict"
  | "duplicate";

export interface InboxPageProps {
  imports: ImportFileDto[];
  jobs: JobRunDto[];
  pans: PanDto[];
  accounts: AccountDto[];
  scheduledJobs?: ScheduledJobDto[];
  staleChips?: FreshnessChipDto[];
  activeSubTab?: InboxSubTab;
  onChangeSubTab?: (tab: InboxSubTab) => void;
  privacy: boolean;
  sampleMode?: boolean;
  onNavigateSettings?: () => void;
  onPreview: (formData: FormData) => Promise<ImportPreviewResponse>;
  onCommit: (
    previewToken: string,
    panConfirmations: Record<string, string>,
    includeConflicts: boolean,
    conflictResolutions: Record<number, string>,
    depositoryAnswers: Record<string, string>,
    accountOverrides: Record<string, number>,
    skipRefresh?: boolean
  ) => Promise<{
    inserted_events: number;
    skipped_duplicates: number;
    inserted_snapshots: number;
    settled_events?: number;
    settled_stored_rows?: number;
  }>;
  onBatchComplete?: () => Promise<void>;
  onReverseImport: (importId: number) => Promise<UndoDecisionDto[]>;
  onRunJob: (jobName: string) => Promise<void>;
}
