import React from "react";
import { cx } from "./cx";

export interface IconButtonProps extends React.ComponentProps<"button"> {
  /** `outline` has a hairline border; `plain` is for dense rows. */
  appearance?: "outline" | "plain";
  tone?: "neutral" | "danger";
  size?: "xs" | "sm" | "md";
}

const SIZES = { xs: "size-6", sm: "size-7", md: "size-8" };

export const IconButton: React.FC<IconButtonProps> = ({
  appearance = "plain",
  tone = "neutral",
  size = "xs",
  className,
  type = "button",
  ...rest
}) => (
  <button
    type={type}
    className={cx(
      "inline-flex shrink-0 items-center justify-center rounded-sm text-ink-muted transition-[color,background-color,transform] duration-fast not-disabled:active:scale-95 not-disabled:active:bg-selected not-disabled:hover:bg-hover disabled:opacity-45 disabled:cursor-not-allowed",
      tone === "danger" ? "not-disabled:hover:text-error" : "not-disabled:hover:text-ink",
      appearance === "outline" && "border border-rule-strong bg-surface-raised",
      SIZES[size],
      className
    )}
    {...rest}
  />
);
