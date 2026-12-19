import type { ColumnDef } from "@tanstack/react-table";
import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerTable } from "../common/LedgerTable";
import { Money } from "../money/Money";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type UncoveredHoldingDto = components["schemas"]["UncoveredHoldingDto"];

/** Uncovered holdings: every one with its value and reason. */
export const UncoveredHoldingsTable: React.FC<{ data: LookThroughResponse; privacy: boolean }> = ({ data, privacy }) => {
  const uncoveredColumns = useMemo<ColumnDef<UncoveredHoldingDto, unknown>[]>(
    () => [
      {
        accessorKey: "name",
        header: "Holding",
        cell: ({ row }) => (
          <div>
            <div className="font-semibold">{row.original.name}</div>
            <div className="font-mono-code text-[11px] text-[var(--cv-ink-muted)]">
              {row.original.isin ?? "No ISIN"} · {row.original.kind}
            </div>
          </div>
        ),
      },
      {
        accessorKey: "asset_class",
        header: "Class",
        cell: ({ row }) => (
          <span className="text-[12px] text-[var(--cv-ink-muted)]">{row.original.asset_class}</span>
        ),
      },
      {
        id: "value",
        accessorFn: (r) => (r.value === null ? -1 : Number(r.value)),
        header: "Value",
        cell: ({ row }) => <Money value={row.original.value} privacy={privacy} decimals={2} />,
      },
      {
        accessorKey: "reason_label",
        header: "Reason",
        cell: ({ row }) => (
          <div>
            <div className="font-semibold">{row.original.reason_label}</div>
            {row.original.reason_detail && (
              <div className="text-[11px] text-[var(--cv-ink-muted)] leading-snug max-w-[360px]">
                {row.original.reason_detail}
              </div>
            )}
          </div>
        ),
      },
      {
        accessorKey: "disclosure_month",
        header: "Disclosure",
        cell: ({ row }) => (
          <span className="font-mono-code text-[11px] text-[var(--cv-ink-muted)]">
            {row.original.disclosure_month ?? "—"}
          </span>
        ),
      },
    ],
    [privacy]
  );

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-[15px] font-semibold">
          Uncovered holdings ({data.uncovered_holdings.length})
        </h2>
        <span className="text-[11px] text-[var(--cv-ink-muted)]">
          Left out of covered value; still in the total base
        </span>
      </div>
      {data.uncovered_holdings.length > 0 ? (
        <LedgerTable
          data={data.uncovered_holdings}
          columns={uncoveredColumns}
          searchPlaceholder="Search uncovered holdings, reasons, or disclosure month…"
          numericColumnIds={["value"]}
        />
      ) : (
        <div className="cv-card p-4 text-[12px] text-[var(--cv-ink-muted)]">
          All priced holdings in the base are covered.
        </div>
      )}
    </section>
  );
};
