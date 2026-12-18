import { InfoTip } from "./InfoTip";

/**
 * Warning-tone "Not verified" pill whose tip gives the one-line reason. Used wherever a holding
 * period rests on a reading no Act, Rule or circular settles (split shares, SGBs): the Tax page,
 * Holdings, Lots and harvesting all show the same note from the same rule.
 */
export function NotVerifiedChip({
  note,
  label = "Holding period",
  text = "Not verified",
}: {
  note: string;
  label?: string;
  text?: string;
}) {
  return (
    <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded-[4px] border border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-warning)] text-[10px] font-semibold whitespace-nowrap normal-case tracking-normal">
      {text}
      <InfoTip label={label} explanation={note} />
    </span>
  );
}
