import React from "react";
import type { components } from "../../api/schema";
import type { OverviewNavigate } from "../../lib/overview";
import { maskInrText } from "../../lib/privacy";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { cx } from "../ui/cx";
import { IconButton } from "../ui/IconButton";
import { CloseIcon } from "../ui/icons";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewMarginNotes: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onDismissNote: (noteKey: string, action: "dismiss" | "snooze") => void;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onDismissNote, onNavigate }) => (
  <aside aria-label="Margin notes" className="space-y-3 xl:sticky xl:top-[calc(var(--spacing-header)+16px)]">
    <div className="flex items-center gap-2">
      <h2 className="text-base font-medium text-ink">Worth knowing</h2>
      <Badge>{data.risk_notes.length}</Badge>
    </div>

    {data.risk_notes.length === 0 ? (
      <p className="max-w-prose cv-card p-4 text-xs text-ink-muted">Nothing needs attention in this scope.</p>
    ) : (
      <ul className="space-y-2.5">
        {data.risk_notes.map((note) => (
          <li key={note.note_key} className="cv-card space-y-2 p-3.5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2">
                <span
                  aria-hidden="true"
                  className={cx(
                    "mt-1 size-2 shrink-0 rounded-full",
                    note.severity === "warning" ? "bg-warning" : "bg-brand"
                  )}
                />
                <h3 className="text-sm font-medium leading-snug text-ink">{note.title}</h3>
              </div>
              <IconButton
                title="Dismiss note"
                aria-label={`Dismiss ${note.title}`}
                onClick={() => onDismissNote(note.note_key, "dismiss")}
                className="-mr-1 -mt-1"
              >
                <CloseIcon className="size-3.5" />
              </IconButton>
            </div>
            <p className="max-w-prose text-xs leading-relaxed text-ink-muted">
              {privacy ? maskInrText(note.body) : note.body}
            </p>
            <div className="flex items-center justify-between gap-2">
              <Button
                variant="link"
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
              >
                {note.link_label} →
              </Button>
              <Button
                variant="linkMuted"
                size="xs"
                aria-label={`Snooze 14d: ${note.title}`}
                onClick={() => onDismissNote(note.note_key, "snooze")}
              >
                Snooze 14d
              </Button>
            </div>
          </li>
        ))}
      </ul>
    )}
  </aside>
);
