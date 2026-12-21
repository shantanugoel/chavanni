import React from "react";

export interface BrandMarkProps {
  size?: number;
  className?: string;
}

/** The ¼ tile. Chavanni means a quarter of a rupee. */
export const BrandMark: React.FC<BrandMarkProps> = ({ size = 28, className = "" }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 32 32"
    fill="none"
    aria-hidden="true"
    className={`shrink-0 ${className}`}
  >
    <rect width="32" height="32" rx="9" fill="var(--cv-brand)" />
    <rect x="0.75" y="0.75" width="30.5" height="30.5" rx="8.25" stroke="#fff" strokeOpacity="0.22" strokeWidth="1.5" />
    <text
      x="16"
      y="22"
      textAnchor="middle"
      fontFamily="var(--font-sans)"
      fontSize="18"
      fontWeight="600"
      fill="#fff"
    >
      ¼
    </text>
  </svg>
);
