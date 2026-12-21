import React from "react";

export interface ToggleSwitchProps {
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  label?: string;
  ariaLabel?: string;
}

/**
 * Accessible switch control replacing awkward text state buttons.
 */
export const ToggleSwitch: React.FC<ToggleSwitchProps> = ({
  checked,
  onChange,
  disabled = false,
  label,
  ariaLabel,
}) => {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel && label ? `${ariaLabel}: ${label}` : ariaLabel || label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="inline-flex min-h-6 items-center gap-2 active:opacity-80 text-xs font-medium disabled:opacity-50 cursor-pointer select-none"
    >
      <span
        className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors ${
          checked
            ? "border-brand bg-brand"
            : "border-rule-strong bg-track"
        }`}
      >
        <span
          className={`inline-block h-3.5 w-3.5 rounded-full transition-transform ${
            checked
              ? "translate-x-4 bg-on-brand"
              : "translate-x-0.5 bg-ink-muted"
          }`}
        />
      </span>
      {label && (
        <span className={checked ? "text-ink" : "text-ink-muted"}>
          {label}
        </span>
      )}
    </button>
  );
};
