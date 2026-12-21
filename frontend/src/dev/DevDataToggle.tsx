import React from "react";
import { devDataMode, setDevDataMode, type DevDataMode } from "./worstCase";

const OPTIONS: Array<[DevDataMode, string]> = [
  ["demo", "Demo data"],
  ["worst", "Worst case"],
];

/** Dev-only switch, deliberately plain so it is not mistaken for the design under test. */
export const DevDataToggle: React.FC = () => {
  const mode = devDataMode();
  return (
    <div
      role="group"
      aria-label="Dev data set"
      style={{
        position: "fixed",
        bottom: 72,
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 2147483647,
        display: "flex",
        gap: 2,
        padding: 3,
        borderRadius: 999,
        background: "#e5e5e5",
        font: "12px system-ui, sans-serif",
        boxShadow: "0 2px 8px rgba(0,0,0,.15)",
      }}
    >
      {OPTIONS.map(([value, label]) => (
        <button
          key={value}
          type="button"
          aria-pressed={mode === value}
          onClick={() => setDevDataMode(value)}
          style={{
            border: 0,
            borderRadius: 999,
            padding: "5px 12px",
            background: mode === value ? "#fff" : "transparent",
            color: "#111",
            cursor: "pointer",
          }}
        >
          {label}
        </button>
      ))}
    </div>
  );
};
