import React from "react";
import type { components } from "../../api/schema";
import type { OverviewNavigate } from "../../lib/overview";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { ArrowUpRightIcon, DatabaseIcon, FileIcon, PlusIcon, UploadIcon } from "../ui/icons";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewOnboarding: React.FC<{
  data: OverviewResponse;
  syncing: boolean;
  onNavigate: OverviewNavigate;
  onOpenManual: () => void;
  onSyncAll: () => void;
  onEnterSample: () => Promise<void> | void;
}> = ({ data, onNavigate, onOpenManual, onEnterSample }) => (
  <div className="space-y-6 max-w-5xl">
    <div className="cv-card p-6 sm:p-8 space-y-3">
      <Badge tone="accent">
        {data.scope_label} · Getting Started
      </Badge>
      <h1 className="text-2xl font-semibold text-ink sm:text-3xl">
        Start with your statements, or explore sample data
      </h1>
      <p className="text-base text-ink-muted max-w-3xl leading-relaxed">
        Your ledger lives on this computer. Import a statement, or explore with sample data first.
      </p>
    </div>

    <div className="grid grid-cols-1 lg:grid-cols-[1.35fr_1fr] gap-4">
      <section className="cv-card p-5 sm:p-6 space-y-4">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-md bg-brand text-on-brand flex items-center justify-center shrink-0">
            <UploadIcon className="w-4 h-4" />
          </div>
          <div className="space-y-1">
            <Badge tone="accent">
              Recommended first step
            </Badge>
            <h2 className="text-lg font-medium text-ink">
              1. Import your detailed CAMS / KFintech CAS
            </h2>
            <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
              The detailed CAS lists every purchase, sale, switch and SIP across your folios,
              with dates and prices. A summary CAS is not enough for returns or cost.
            </p>
          </div>
        </div>

        <ol className="space-y-2.5 text-sm text-ink leading-relaxed pl-4 list-decimal marker:text-accent marker:font-medium">
          <li>
            Go to the official CAMS website{" "}
            <a
              href="https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement"
              target="_blank"
              rel="noreferrer"
              className="text-accent underline"
            >
              camsonline.com
            </a>{" "}
            (Statements → CAS - CAMS+KFintech), the{" "}
            <a
              href="https://mfs.kfintech.com/investor/General/ConsolidatedAccountStatement"
              target="_blank"
              rel="noreferrer"
              className="text-accent underline"
            >
              KFintech CAS page
            </a>
            , or{" "}
            <a
              href="https://www.mfcentral.com"
              target="_blank"
              rel="noreferrer"
              className="text-accent underline"
            >
              MFCentral
            </a>
            , the joint CAMS and KFintech portal.
          </li>
          <li>
            Choose statement type <strong>Detailed</strong> — not <strong>Summary</strong> — and
            include zero-balance folios too.
          </li>
          <li>
            Ask for all folios from the earliest date you invested until today: on CAMS enter
            01/01/1990 as the start date. On MFCentral one request covers up to 365 days, so
            download one Detailed CAS for each year you need.
          </li>
          <li>
            The PDF is emailed to the address registered in your folios, protected with the
            password you set. Upload it in Inbox → Import statement; enter the password there or
            save it first in Settings → Security &amp; Secrets.
          </li>
        </ol>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button
            onClick={() => onNavigate("inbox")}
            variant="primary"
            size="md"
          >
            <FileIcon className="w-3.5 h-3.5" />
            <span>Import statements</span>
            <ArrowUpRightIcon className="w-3.5 h-3.5" />
          </Button>
          <Button
            onClick={onOpenManual}
            variant="secondary"
            size="sm"
          >
            <PlusIcon className="w-3.5 h-3.5" />
            <span>Add a holding manually</span>
          </Button>
        </div>
        <p className="max-w-prose text-xs text-ink-muted leading-relaxed">
          Also accepts NSDL/CDSL demat statements, Zerodha tradebooks, CDSL Easi files and
          Chavanni CSV.
        </p>
      </section>

      <section className="cv-card p-5 sm:p-6 space-y-4 flex flex-col">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-md border border-rule bg-hover text-ink-muted flex items-center justify-center shrink-0">
            <DatabaseIcon className="w-4 h-4" />
          </div>
          <div className="space-y-1">
            <h2 className="text-lg font-medium text-ink">
              2. Explore with sample data
            </h2>
            <p className="max-w-prose text-sm text-ink-muted leading-relaxed">
              Open a made-up family portfolio in a separate database. Your ledger, imports and
              backups stay untouched; feeds do not run.
            </p>
          </div>
        </div>
        <ul className="text-xs text-ink-muted space-y-1.5 leading-relaxed list-disc pl-4">
          <li>A permanent <strong>Sample data</strong> label is shown on every page while it is open.</li>
          <li>Try imports, edits, exports and backups safely.</li>
          <li><strong>Leave</strong> returns to your ledger and deletes the sample database.</li>
        </ul>
        <Button
          onClick={() => void onEnterSample()}
          size="lg"
          className="mt-auto w-full"
        >
          <DatabaseIcon className="w-3.5 h-3.5" />
          <span>Explore with sample data</span>
        </Button>
      </section>
    </div>
  </div>
);
