import React from "react";
import { cx } from "./cx";

export type FieldSize = "xs" | "sm" | "md";

const SIZES: Record<FieldSize, string> = {
  xs: "min-h-6 px-2 text-2xs",
  sm: "min-h-8 px-2.5 text-xs",
  md: "min-h-9 px-2.5 text-sm",
};

export function fieldClass(size: FieldSize = "md", className?: string): string {
  return cx(
    "rounded-sm border border-rule-strong bg-surface-raised text-ink transition-[border-color,box-shadow] duration-fast placeholder:text-ink-muted focus:border-accent disabled:opacity-60",
    SIZES[size],
    className
  );
}

interface FieldStyle {
  fieldSize?: FieldSize;
  /** For codes, folios, PANs and units, set in the mono typeface. */
  mono?: boolean;
}

export const Input: React.FC<React.ComponentProps<"input"> & FieldStyle> = ({
  fieldSize,
  mono,
  className,
  ...rest
}) => <input className={fieldClass(fieldSize, cx(mono && "font-mono", className))} {...rest} />;

export const Select: React.FC<React.ComponentProps<"select"> & FieldStyle> = ({
  fieldSize,
  mono,
  className,
  ...rest
}) => <select className={fieldClass(fieldSize, cx("cv-select pr-7", mono && "font-mono", className))} {...rest} />;
