import { AlertTriangle, Info, X } from "lucide-react";
import React from "react";
import type { components } from "../../api/schema";
import type { OverviewNavigate } from "../../lib/overview";
import { maskInrText } from "../../lib/privacy";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewMarginNotes: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onDismissNote: (noteKey: string, action: "dismiss" | "snooze") => void;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onDismissNote, onNavigate }) => (
        <aside aria-label="Margin notes" className="space-y-3 xl:sticky xl:top-[68px]">
          <div className="flex items-center justify-between">
            <h2 className="text-[11px] font-semibold text-[var(--cv-ink-muted)] uppercase tracking-[0.08em]">
              Margin Notes
            </h2>
            <span className="px-1.5 py-0.5 rounded-full bg-[var(--cv-surface-sunken)] text-[11px] font-semibold text-[var(--cv-ink-muted)]">
              {data.risk_notes.length}
            </span>
          </div>

          {data.risk_notes.length === 0 ? (
            <div className="cv-card p-4 text-[12.5px] text-[var(--cv-ink-muted)]">
              No active risk or tax alerts in this scope.
            </div>
          ) : (
            data.risk_notes.map((note) => (
              <div
                key={note.note_key}
                className={`cv-card p-3.5 space-y-2 border-l-[3px] ${
                  note.severity === "warning"
                    ? "border-l-[var(--cv-warning)]"
                    : "border-l-[var(--cv-accent)]"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-start gap-1.5 text-[13px] font-semibold leading-snug">
                    {note.severity === "warning" ? (
                      <AlertTriangle className="w-3.5 h-3.5 text-[var(--cv-warning)] shrink-0 mt-0.5" />
                    ) : (
                      <Info className="w-3.5 h-3.5 text-[var(--cv-accent)] shrink-0 mt-0.5" />
                    )}
                    <span>{note.title}</span>
                  </div>
                  <button
                    type="button"
                    title="Dismiss note"
                    aria-label={`Dismiss ${note.title}`}
                    onClick={() => onDismissNote(note.note_key, "dismiss")}
                    className="text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] p-0.5 rounded-[4px]"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
                <p className="text-[12px] text-[var(--cv-ink-muted)] leading-relaxed">
                  {privacy ? maskInrText(note.body) : note.body}
                </p>
                <div className="flex items-center justify-between pt-1 border-t border-[var(--cv-rule)]">
                  <button
                    type="button"
                    onClick={() => {
                      if (note.link_path.startsWith("/tax")) {
                        const m = note.link_path.match(/[?&]pan_id=([^&]+)/);
                        onNavigate("tax", { panId: m ? decodeURIComponent(m[1]) : undefined });
                      } else if (note.link_path.startsWith("/reconcile")) {
                        onNavigate("reconcile");
                      } else if (note.link_path.startsWith("/overlap")) {
                        onNavigate("overlap");
                      } else if (note.link_path.startsWith("/inbox")) {
                        onNavigate("inbox");
                      } else {
                        onNavigate("holdings");
                      }
                    }}
                    className="text-[12px] font-semibold text-[var(--cv-accent)] hover:underline"
                  >
                    {note.link_label} →
                  </button>
                  <button
                    type="button"
                    onClick={() => onDismissNote(note.note_key, "snooze")}
                    className="text-[11px] text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)]"
                  >
                    Snooze 14d
                  </button>
                </div>
              </div>
            ))
          )}
        </aside>
  );
