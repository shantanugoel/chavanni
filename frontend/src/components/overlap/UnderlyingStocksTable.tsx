import type { ColumnDef } from "@tanstack/react-table";
import React, { useMemo } from "react";
import type { components } from "../../api/schema";
import { LedgerTable } from "../common/LedgerTable";
import { Money } from "../money/Money";
import { Card } from "../ui";

type LookThroughResponse = components["schemas"]["LookThroughResponse"];
type UnderlyingStockDto = components["schemas"]["UnderlyingStockDto"];

/** Searchable Look-through Underlying Companies. */
export const UnderlyingStocksTable: React.FC<{ data: LookThroughResponse; privacy: boolean }> = ({ data, privacy }) => {
  const stockColumns = useMemo<ColumnDef<UnderlyingStockDto, unknown>[]>(
    () => [
      {
        accessorKey: "name",
        header: "Company",
        cell: ({ row }) => (
          <div>
            <div className="font-semibold">{row.original.name}</div>
            <div className="font-mono-code text-xs text-ink-muted">
              {row.original.isin ?? "No ISIN"}
            </div>
            {row.original.note && (
              <div className="text-xs text-warning leading-snug max-w-[260px]">
                {row.original.note}
              </div>
            )}
          </div>
        ),
      },
      {
        id: "sector_cap",
        accessorFn: (r) => `${r.sector} · ${r.market_cap}`,
        header: "Sector / Cap",
        cell: ({ row }) => (
          <span className="text-sm text-ink-muted">
            {row.original.sector} · {row.original.market_cap}
          </span>
        ),
      },
      {
        id: "direct_pct",
        accessorFn: (r) => Number(r.direct_pct),
        header: "Direct %",
        cell: ({ row }) => `${row.original.direct_pct}%`,
      },
      {
        id: "fund_pct",
        accessorFn: (r) => Number(r.fund_pct),
        header: "Via funds & ETFs %",
        cell: ({ row }) => `${row.original.fund_pct}%`,
      },
      {
        id: "total_pct",
        accessorFn: (r) => Number(r.total_pct),
        header: "Total % of companies",
        cell: ({ row }) => {
          const dPct = Number(row.original.direct_pct || 0);
          const fPct = Number(row.original.fund_pct || 0);
          const tot = Math.max(0.1, dPct + fPct);
          return (
            <div className="inline-flex items-center justify-end gap-2">
              <div
                className="w-12 h-1.5 rounded-full bg-surface-track overflow-hidden hidden sm:flex"
                title={`Direct ${dPct}% · Via funds & ETFs ${fPct}%`}
              >
                <div
                  style={{ width: `${(dPct / tot) * 100}%`, backgroundColor: "var(--cv-accent)" }}
                />
                <div
                  style={{ width: `${(fPct / tot) * 100}%`, backgroundColor: "var(--cv-chart-compare)" }}
                />
              </div>
              <span className="font-semibold">{row.original.total_pct}%</span>
            </div>
          );
        },
      },
      {
        id: "total_value",
        accessorFn: (r) => Number(r.total_value),
        header: "Total Value",
        cell: ({ row }) => <Money value={row.original.total_value} privacy={privacy} />,
      },
      {
        id: "via_names",
        accessorFn: (r) => (r.via_names.length > 0 ? r.via_names.join(", ") : "Direct only"),
        header: "Held via funds / ETFs",
        cell: ({ row }) => {
          const text =
            row.original.via_names.length > 0 ? row.original.via_names.join(", ") : "Direct only";
          return (
            <span
              title={text}
              className="text-xs text-ink-muted max-w-[240px] truncate block"
            >
              {text}
            </span>
          );
        },
      },
    ],
    [privacy]
  );

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">
          True Underlying Company Exposure ({data.underlying_stocks.length} companies)
        </h2>
        <div className="flex items-center gap-3 text-xs text-ink-muted">
          <span className="hidden md:inline-flex items-center gap-1">
            <span className="w-2.5 h-2 rounded-swatch bg-chart-main" /> Direct
          </span>
          <span className="hidden md:inline-flex items-center gap-1">
            <span className="w-2.5 h-2 rounded-swatch bg-chart-compare" /> Via funds &amp; ETFs
          </span>
          <span>% of {data.stock_pct_base}</span>
        </div>
      </div>

      <LedgerTable
        data={data.underlying_stocks}
        columns={stockColumns}
        searchPlaceholder="Search company, ISIN, sector, or fund…"
        numericColumnIds={["direct_pct", "fund_pct", "total_pct", "total_value"]}
        renderCards={(rows) => (
          <Card className="divide-y divide-rule" data-testid="underlying-companies-cards">
            {rows.length === 0 ? (
              <div className="p-4 text-center text-sm text-ink-muted">No matching records.</div>
            ) : (
              rows.map((r) => (
                <article key={r.isin ?? r.name} className="p-3 space-y-1 text-sm">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="font-semibold break-words">{r.name}</div>
                      <div className="text-xs text-ink-muted">
                        {r.sector} · {r.market_cap}
                      </div>
                    </div>
                    <div className="shrink-0 text-right">
                      <div className="font-semibold">{r.total_pct}%</div>
                      <div className="text-xs text-ink-muted">
                        <Money value={r.total_value} privacy={privacy} />
                      </div>
                    </div>
                  </div>
                  {r.via_names.length > 0 ? (
                    <details className="text-xs text-ink-muted">
                      <summary className="cursor-pointer">
                        Direct {r.direct_pct}% · Via {r.via_names.length}{" "}
                        {r.via_names.length === 1 ? "fund or ETF" : "funds & ETFs"} {r.fund_pct}%
                      </summary>
                      <ul className="mt-1 space-y-0.5 pl-3.5">
                        {r.via_names.map((name) => (
                          <li key={name}>{name}</li>
                        ))}
                      </ul>
                    </details>
                  ) : (
                    <div className="text-xs text-ink-muted">Direct only</div>
                  )}
                  {r.note && <div className="text-xs text-warning leading-snug">{r.note}</div>}
                </article>
              ))
            )}
          </Card>
        )}
      />
    </section>
  );
};
