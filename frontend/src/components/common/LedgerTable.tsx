import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
  type Table,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, Search, X } from "lucide-react";
import React, { useEffect, useRef, useState } from "react";

export interface LedgerTableProps<T> {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  searchPlaceholder?: string;
  onRowClick?: (row: T) => void;
  footerRow?: React.ReactNode | ((rows: T[]) => React.ReactNode);
  emptyMessage?: string;
  initialSorting?: SortingState;
  numericColumnIds?: string[];
  renderToolbar?: (filteredRows: T[]) => React.ReactNode;
  getRowId?: (row: T) => string | number;
  selectedRowId?: string | number | null;
  compact?: boolean;
  defaultFilter?: string;
  /** Optional expanded content under a row (controlled by the caller). */
  isRowExpanded?: (row: T) => boolean;
  renderExpandedRow?: (row: T) => React.ReactNode;
  /** Phone card view using the same filtered and sorted rows as the table. */
  renderCards?: (rows: T[], table: Table<T>) => React.ReactNode;
}

export function LedgerTable<T>({
  data,
  columns,
  searchPlaceholder = "Filter rows…",
  onRowClick,
  footerRow,
  emptyMessage = "No matching records.",
  initialSorting = [],
  numericColumnIds = [],
  renderToolbar,
  getRowId,
  selectedRowId,
  compact = false,
  defaultFilter = "",
  isRowExpanded,
  renderExpandedRow,
  renderCards,
}: LedgerTableProps<T>) {
  const [sorting, setSorting] = useState<SortingState>(initialSorting);
  const [globalFilter, setGlobalFilter] = useState(defaultFilter);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.key === "/" &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        document.activeElement?.tagName !== "INPUT" &&
        document.activeElement?.tagName !== "TEXTAREA" &&
        document.activeElement?.tagName !== "SELECT"
      ) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const table = useReactTable({
    data,
    columns,
    state: { sorting, globalFilter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });

  const numSet = new Set(numericColumnIds);
  const filteredRows = table.getFilteredRowModel().rows;
  const renderedRows = table.getRowModel().rows;
  const visibleRows = renderedRows.map((r) => r.original);
  const footer =
    typeof footerRow === "function" ? footerRow(visibleRows) : footerRow;

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative w-full max-w-xs">
          <Search className="w-3.5 h-3.5 text-[var(--cv-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
          <input
            ref={inputRef}
            type="text"
            value={globalFilter}
            onChange={(e) => setGlobalFilter(e.target.value)}
            placeholder={searchPlaceholder}
            className="w-full pl-8 pr-8 py-1.5 text-[13px] rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink)] placeholder:text-[var(--cv-ink-muted)] focus:border-[var(--cv-accent)] transition-colors"
          />
          {globalFilter ? (
            <button
              type="button"
              aria-label="Clear filter"
              onClick={() => setGlobalFilter("")}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--cv-ink-muted)] hover:text-[var(--cv-ink)] p-0.5"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          ) : (
            <kbd className="cv-kbd absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none">
              /
            </kbd>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {renderToolbar && renderToolbar(filteredRows.map((r) => r.original))}
          <span
            className={`text-[12px] text-[var(--cv-ink-muted)] whitespace-nowrap ${
              renderCards ? "hidden md:inline" : ""
            }`}
          >
            {globalFilter
              ? `Showing ${filteredRows.length} of ${data.length}`
              : `${data.length} ${data.length === 1 ? "row" : "rows"}`}
          </span>
        </div>
      </div>

      {renderCards && <div className="md:hidden">{renderCards(visibleRows, table)}</div>}
      <div className={`${renderCards ? "hidden md:block" : ""} cv-card overflow-x-auto`} tabIndex={0} aria-label="Scrollable table">
        <table className={`cv-ledger-table ${compact ? "cv-ledger-table-compact" : ""}`}>
          <thead>
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((header, idx) => {
                  const isNum = numSet.has(header.column.id);
                  const canSort = header.column.getCanSort();
                  const sorted = canSort ? header.column.getIsSorted() : false;
                  return (
                    <th
                      key={header.id}
                      onClick={canSort ? header.column.getToggleSortingHandler() : undefined}
                      className={`${isNum ? "num" : ""} ${idx === 0 ? "cv-sticky-col" : ""} ${
                        canSort ? "cursor-pointer select-none hover:text-[var(--cv-ink)]" : ""
                      }`}
                    >
                      <span className="inline-flex items-center gap-1">
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        {sorted === "asc" && <ArrowUp className="w-3 h-3 text-[var(--cv-accent)]" />}
                        {sorted === "desc" && (
                          <ArrowDown className="w-3 h-3 text-[var(--cv-accent)]" />
                        )}
                      </span>
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.length === 0 ? (
              <tr>
                <td
                  colSpan={columns.length}
                  className="text-center py-8 text-[var(--cv-ink-muted)]"
                >
                  {/* Stays in view when the table is wider than a phone. */}
                  <div className="sticky left-4 mx-auto w-fit max-w-[calc(100vw-4rem)]">
                    {emptyMessage}
                  </div>
                </td>
              </tr>
            ) : (
              table.getRowModel().rows.map((row) => {
                const rowKey = getRowId ? getRowId(row.original) : undefined;
                const isSelected =
                  selectedRowId !== null &&
                  selectedRowId !== undefined &&
                  rowKey !== undefined &&
                  rowKey === selectedRowId;
                const expanded = isRowExpanded ? isRowExpanded(row.original) : false;
                return (
                  <React.Fragment key={row.id}>
                    <tr
                      data-selected={isSelected ? "true" : undefined}
                      tabIndex={onRowClick ? 0 : undefined}
                      onClick={
                        onRowClick
                          ? (e) => {
                              // A focused row is the place Esc returns to when its panel closes.
                              e.currentTarget.focus({ preventScroll: true });
                              onRowClick(row.original);
                            }
                          : undefined
                      }
                      onKeyDown={
                        onRowClick
                          ? (e) => {
                              if (e.target !== e.currentTarget) return;
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                onRowClick(row.original);
                              }
                            }
                          : undefined
                      }
                      className={onRowClick ? "cursor-pointer" : ""}
                    >
                      {row.getVisibleCells().map((cell, idx) => {
                        const isNum = numSet.has(cell.column.id);
                        return (
                          <td
                            key={cell.id}
                            className={`${isNum ? "num" : ""} ${idx === 0 ? "cv-sticky-col" : ""}`}
                          >
                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                          </td>
                        );
                      })}
                    </tr>
                    {expanded && renderExpandedRow && (
                      <tr className="cv-expanded-row">
                        <td colSpan={columns.length}>
                          <div className="cv-expanded-cell min-w-0">{renderExpandedRow(row.original)}</div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })
            )}
          </tbody>
          {footer && <tfoot>{footer}</tfoot>}
        </table>
      </div>
    </div>
  );
}
