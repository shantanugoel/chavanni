import React from "react";
import { cx } from "./cx";
import { fieldClass } from "./Field";
import { SearchIcon } from "./icons";

export interface SearchFieldProps extends React.ComponentProps<"input"> {
  /** Shown at the right edge, such as a clear button or a shortcut key. */
  trailing?: React.ReactNode;
}

export const SearchField: React.FC<SearchFieldProps> = ({
  trailing,
  className,
  type = "search",
  ...rest
}) => (
  <div className={cx("relative", className)}>
    <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-ink-muted" />
    <input type={type} autoComplete="off" className={fieldClass("md", "cv-search w-full pl-8")} {...rest} />
    {trailing && (
      <div className="absolute inset-y-0 right-1.5 flex items-center">{trailing}</div>
    )}
  </div>
);
