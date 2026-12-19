import React from "react";
import type { UnknownFileDetail } from "../../lib/inbox";

/** Structured guidance for a file no parser fits: kind, columns and what to download instead. */
export const UnknownFileGuidance: React.FC<{ info: UnknownFileDetail }> = ({ info }) => {
  return (
    <div
      role="alert"
      className="p-3 rounded-[6px] border border-[var(--cv-warning)] bg-[var(--cv-warning-soft)] text-[12px] space-y-2"
    >
      <div className="font-semibold text-[var(--cv-warning)]">
        {info.brand
          ? `This looks like a ${info.brand} export (${info.file_kind_label.toLowerCase()}).`
          : `Chavanni can't read this ${info.file_kind_label.toLowerCase()} yet.`}
      </div>
      {info.columns.length > 0 ? (
        <div>
          <div className="font-semibold">Columns found</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {info.columns.map((col, idx) => (
              <span
                key={`${col}-${idx}`}
                className="px-1.5 py-0.5 rounded-[4px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code text-[11px]"
              >
                {col}
              </span>
            ))}
            {(info.other_columns ?? 0) > 0 && (
              <span className="px-1.5 py-0.5 text-[11px] text-[var(--cv-ink-muted)]">
                and {info.other_columns} other{info.other_columns === 1 ? "" : "s"}
              </span>
            )}
          </div>
        </div>
      ) : (
        <div className="text-[var(--cv-ink-muted)]">No column headings were found.</div>
      )}
      <div>
        <div className="font-semibold">Supported formats</div>
        <ul className="list-disc pl-5 space-y-0.5 text-[var(--cv-ink-muted)]">
          {info.supported_formats.map((f) => (
            <li key={f.name}>
              <span className="font-semibold text-[var(--cv-ink)]">{f.name}</span> ({f.format}):{" "}
              {f.download}
            </li>
          ))}
        </ul>
      </div>
      <div>
        <div className="font-semibold">Download this instead</div>
        <ul className="list-disc pl-5 space-y-0.5 text-[var(--cv-ink-muted)]">
          {info.recommended_downloads.map((f) => (
            <li key={f.name}>
              <span className="font-semibold text-[var(--cv-ink)]">{f.name}</span>: {f.download}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
};
