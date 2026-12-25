import type { ColumnDef } from "@tanstack/react-table";
import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerTable } from "../common/LedgerTable";
import { assetKind } from "../common/marks/kinds";
import { Mark } from "../common/marks/Mark";
import { InstrumentName, OpensUp, TwoLineRow } from "../common/TwoLineRow";
import { Money } from "../money/Money";
import { Card } from "../ui";
import { instrumentKindLabel } from "../../lib/labels";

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
          <div className="flex items-center gap-3" title={row.original.isin ?? "No ISIN"}>
            <Mark
              name={assetKind(row.original.kind, row.original.asset_class)}
              label={`${instrumentKindLabel(row.original.kind)}, ${row.original.asset_class}`}
              row
            />
            <div className="font-semibold">{row.original.name}</div>
          </div>
        ),
      },
      {
        accessorKey: "asset_class",
        header: "Class",
        cell: ({ row }) => (
          <span className="text-sm text-ink-muted">{row.original.asset_class}</span>
        ),
      },
      {
        id: "value",
        accessorFn: (r) => (r.value === null ? -1 : Number(r.value)),
        header: "Value",
        cell: ({ row }) => <Money value={row.original.value} privacy={privacy} short />,
      },
      {
        accessorKey: "reason_label",
        header: "Reason",
        cell: ({ row }) => (
          <div>
            <div className="font-semibold">{row.original.reason_label}</div>
            {row.original.reason_detail && (
              <div className="text-xs text-ink-muted leading-snug max-w-[360px]">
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
          <span className="font-mono-figure text-xs text-ink-muted">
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
        <h2 className="text-lg font-semibold">
          Uncovered holdings ({data.uncovered_holdings.length})
        </h2>
      </div>
      {data.uncovered_holdings.length > 0 ? (
        <LedgerTable
          data={data.uncovered_holdings}
          columns={uncoveredColumns}
          hiddenColumnIds={["asset_class"]}
          searchPlaceholder="Search uncovered holdings, reasons, or disclosure month…"
          numericColumnIds={["value"]}
          renderCards={(rows) => (
            <div className="space-y-2" data-testid="uncovered-holdings-cards">
              {rows.length === 0 ? (
                <Card className="p-4 text-center text-sm text-ink-muted">
                  No matching records.
                </Card>
              ) : (
                rows.map((u) => (
                  <Card as="article" key={`${u.name}-${u.kind}-${u.isin ?? ""}`} className="mk-play px-3 py-2.5 text-sm">
                    <OpensUp
                      summary={
                          <TwoLineRow
                            mark={
                              <Mark
                                name={assetKind(u.kind, u.asset_class)}
                                label={`${instrumentKindLabel(u.kind)}, ${u.asset_class}`}
                                row
                              />
                            }
                            title={<InstrumentName name={u.name} />}
                            value={<Money value={u.value} privacy={privacy} short />}
                            note={u.reason_label}
                            subvalue={u.disclosure_month}
                          />
                      }
                    >
                      <div className="mt-2 text-xs text-ink-muted leading-snug">
                        {u.value !== null && (
                          <div>
                            <Money value={u.value} privacy={privacy} decimals={2} />
                          </div>
                        )}
                        {u.reason_detail} {u.isin && <span className="font-mono-code">{u.isin}</span>}
                      </div>
                    </OpensUp>
                  </Card>
                ))
              )}
            </div>
          )}
        />
      ) : (
        <Card className="p-4 text-sm text-ink-muted">
          All priced holdings in the base are covered.
        </Card>
      )}
    </section>
  );
};
