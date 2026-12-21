import React from "react";
import type { UnknownFileDetail } from "../../lib/inbox";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";

/** Structured guidance for a file no parser fits: kind, columns and what to download instead. */
export const UnknownFileGuidance: React.FC<{
  info: UnknownFileDetail;
  onMatchColumns?: () => void;
}> = ({ info, onMatchColumns }) => {
  return (
    <div
      role="alert"
      className="p-3 rounded-md border border-warning bg-warning-soft text-xs space-y-2"
    >
      <div className="font-medium text-warning">
        {info.brand
          ? `This looks like a ${info.brand} export (${info.file_kind_label}).`
          : info.file_kind === "damaged_pdf"
            ? "This PDF looks damaged or incomplete."
            : `Chavanni can't read this ${info.file_kind_label} yet.`}
      </div>
      {info.file_kind === "damaged_pdf" && (
        <div>Download it again from the source and import the new file.</div>
      )}
      {info.columns.length > 0 ? (
        <div>
          <div className="font-medium">Columns found</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {info.columns.map((col, idx) => (
              <Badge
                key={`${col}-${idx}`}
                 mono
              >
                {col}
              </Badge>
            ))}
            {(info.other_columns ?? 0) > 0 && (
              <span className="px-1.5 py-0.5 text-2xs text-ink-muted">
                and {info.other_columns} other{info.other_columns === 1 ? "" : "s"}
              </span>
            )}
          </div>
        </div>
      ) : (
        info.file_kind !== "damaged_pdf" && (
          <div className="text-ink-muted">No column headings were found.</div>
        )
      )}
      {info.mapping_missing && info.mapping_missing.length > 0 && (
        <div>
          <div className="font-medium">Saved mapping still needs answers</div>
          <ul className="list-disc pl-5 space-y-0.5 text-ink-muted">
            {info.mapping_missing.map((m, idx) => (
              <li key={idx}>{m}</li>
            ))}
          </ul>
        </div>
      )}
      {(info.can_match_columns ?? ["csv", "excel"].includes(info.file_kind)) &&
        onMatchColumns && (
          <Button
            onClick={onMatchColumns}
            variant="primary"
            size="sm"
          >
            Match the columns yourself
          </Button>
        )}
      <div>
        <div className="font-medium">Supported formats</div>
        <ul className="list-disc pl-5 space-y-0.5 text-ink-muted">
          {info.supported_formats.map((f) => (
            <li key={f.name}>
              <span className="font-medium text-ink">{f.name}</span> ({f.format}):{" "}
              {f.download}
            </li>
          ))}
        </ul>
      </div>
      <div>
        <div className="font-medium">Download this instead</div>
        <ul className="list-disc pl-5 space-y-0.5 text-ink-muted">
          {info.recommended_downloads.map((f) => (
            <li key={f.name}>
              <span className="font-medium text-ink">{f.name}</span>: {f.download}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
};
