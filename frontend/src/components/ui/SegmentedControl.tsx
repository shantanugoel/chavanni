import React, { useEffect, useRef } from "react";
import { cx } from "./cx";
import type { IconComponent } from "./icons";

export interface SegmentOption<T extends string> {
  value: T;
  label: React.ReactNode;
  icon?: IconComponent;
}

export interface SegmentedControlProps<T extends string> {
  options: ReadonlyArray<SegmentOption<T>>;
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  size?: "sm" | "md";
  className?: string;
}

/** One choice out of a few. On a narrow screen the options stay on one line and scroll sideways. */
export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  size = "sm",
  className,
}: SegmentedControlProps<T>) {
  const track = useRef<HTMLDivElement>(null);
  // Keeps the chosen option in view when the row is wider than the screen.
  useEffect(() => {
    const row = track.current;
    const active = row?.querySelector<HTMLElement>('[aria-pressed="true"]');
    if (!row || !active) return;
    const left = active.offsetLeft;
    if (left < row.scrollLeft || left + active.offsetWidth > row.scrollLeft + row.clientWidth) {
      row.scrollLeft = left - (row.clientWidth - active.offsetWidth) / 2;
    }
  }, [value]);
  return (
    <div
      ref={track}
      role="group"
      aria-label={ariaLabel}
      className={cx(
        "cv-scroll-x relative inline-flex min-w-0 max-w-full gap-0.5 overflow-x-auto overscroll-x-contain rounded-sm bg-track p-0.5 [scrollbar-width:none]",
        className
      )}
    >
      {options.map(({ value: option, label, icon: Icon }) => {
        const active = option === value;
        return (
          <button
            key={option}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(option)}
            className={cx(
              "inline-flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-xs [&>svg]:-translate-y-px border font-medium transition-colors duration-fast",
              size === "md"
                ? "min-h-7 px-3 text-sm has-[>svg]:pl-2"
                : "min-h-6 px-2.5 text-xs has-[>svg]:pl-1.5",
              active
                ? "border-rule bg-surface-raised text-ink shadow-card"
                : "border-transparent text-ink-muted hover:text-ink active:bg-selected"
            )}
          >
            {Icon && <Icon className="size-3.5" aria-hidden="true" />}
            {label}
          </button>
        );
      })}
    </div>
  );
}
