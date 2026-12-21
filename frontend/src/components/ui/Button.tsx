import React from "react";
import { cx } from "./cx";

export type ButtonVariant =
  | "primary"
  | "accent"
  | "secondary"
  | "ghost"
  | "warning"
  | "danger"
  | "dangerOutline"
  | "link"
  | "linkMuted"
  | "linkDanger";
export type ButtonSize = "xs" | "sm" | "md" | "lg";

const SHAPE =
  "inline-flex items-center justify-center gap-1.5 font-medium transition-[background,box-shadow,transform,color,border-color] duration-fast ease-out disabled:opacity-50 disabled:cursor-not-allowed [&>svg]:-translate-y-px";
const PILL = "rounded-full text-center active:scale-[0.98] disabled:active:scale-100";

const VARIANTS: Record<ButtonVariant, string> = {
  primary: `${PILL} text-primary-ink shadow-button bg-primary not-disabled:hover:bg-primary-hover`,
  accent: `${PILL} text-accent-ink shadow-button bg-accent not-disabled:hover:bg-accent-hover`,
  secondary: `${PILL} border border-rule-strong bg-surface-raised text-ink not-disabled:hover:bg-hover`,
  ghost: `${PILL} text-ink-muted not-disabled:hover:bg-hover not-disabled:hover:text-ink`,
  warning: `${PILL} bg-warning text-warning-ink not-disabled:hover:opacity-90`,
  danger: `${PILL} bg-error text-error-ink not-disabled:hover:opacity-90`,
  dangerOutline: `${PILL} border border-error/35 bg-error-soft text-error not-disabled:hover:border-error`,
  link: "text-accent underline-offset-2 active:opacity-70 hover:underline",
  linkMuted: "text-ink-muted underline-offset-2 active:opacity-70 hover:text-ink hover:underline",
  linkDanger: "text-error underline-offset-2 active:opacity-70 hover:underline",
};

const PILL_SIZES: Record<ButtonSize, string> = {
  xs: "min-h-6 px-2.5 has-[>svg:first-child:not(:only-child)]:pl-1.5 text-2xs whitespace-nowrap",
  sm: "min-h-7 px-3 has-[>svg:first-child:not(:only-child)]:pl-2 text-xs whitespace-nowrap",
  md: "min-h-8 px-3.5 has-[>svg:first-child:not(:only-child)]:pl-2.5 text-sm",
  lg: "min-h-10 px-5 has-[>svg:first-child:not(:only-child)]:pl-4 text-base",
};
const LINK_SIZES: Record<ButtonSize, string> = {
  xs: "min-h-6 text-2xs",
  sm: "min-h-6 text-xs",
  md: "min-h-6 text-sm",
  lg: "min-h-6 text-base",
};

export interface ButtonStyle {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

export function buttonClass(
  { variant = "secondary", size = "sm" }: ButtonStyle = {},
  className?: string
): string {
  const sizes = variant.startsWith("link") ? LINK_SIZES : PILL_SIZES;
  return cx(SHAPE, VARIANTS[variant], sizes[size], className);
}

export const Button: React.FC<React.ComponentProps<"button"> & ButtonStyle> = ({
  variant,
  size,
  className,
  type = "button",
  ...rest
}) => <button type={type} className={buttonClass({ variant, size }, className)} {...rest} />;

/** A link that looks like a button, for real navigation and downloads. */
export const ButtonLink: React.FC<React.ComponentProps<"a"> & ButtonStyle> = ({
  variant,
  size,
  className,
  ...rest
}) => (
  <a
    className={buttonClass({ variant, size }, className)}
    {...rest}
  />
);
