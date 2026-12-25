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
import { ArrowDown, ArrowUp, Search, X } from "../ui/icons";
import React, { useEffect, useRef, useState } from "react";
import { takesTyping } from "../../lib/keyboard";
import { Button, Card, IconButton, Input } from "../ui";

export interface LedgerTableProps<T> {
  data: T[];
  columns: ColumnDef<T, unknown>[];
  searchPlaceholder?: string;
  onRowClick?: (row: T) => void;
  footerRow?: React.ReactNode | ((rows: T[]) => React.ReactNode);
  emptyMessage?: string;
  initialSorting?: SortingState;
  numericColumnIds?: string[];
  /** Keep the first column in view while a wide table scrolls sideways. */
  stickyFirstColumn?: boolean;
  /** Columns that are not drawn but can still be sorted by. */
  hiddenColumnIds?: string[];
  renderToolbar?: (filteredRows: T[], table: Table<T>) => React.ReactNode;
  getRowId?: (row: T) => string | number;
  selectedRowId?: string | number | null;
  compact?: boolean;
  defaultFilter?: string;
  /** Optional expanded content under a row (controlled by the caller). */
  isRowExpanded?: (row: T) => boolean;
  renderExpandedRow?: (row: T) => React.ReactNode;
  /** Phone card view using the same filtered and sorted rows as the table. */
  renderCards?: (rows: T[], table: Table<T>) => React.ReactNode;
  /** Draw this many rows at first, with a button for more. Filter, sort and totals use them all. */
  rowsAtOnce?: number;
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
  hiddenColumnIds = [],
  stickyFirstColumn = true,
  renderToolbar,
  getRowId,
  selectedRowId,
  compact = false,
  defaultFilter = "",
  isRowExpanded,
  renderExpandedRow,
  renderCards,
  rowsAtOnce = Infinity,
}: LedgerTableProps<T>) {
  const [sorting, setSorting] = useState<SortingState>(initialSorting);
  const [globalFilter, setGlobalFilter] = useState(defaultFilter);
  const [rowLimit, setRowLimit] = useState(rowsAtOnce);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.key === "/" &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        !takesTyping(document.activeElement)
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
    state: {
      sorting,
      globalFilter,
      columnVisibility: Object.fromEntries(hiddenColumnIds.map((id) => [id, false])),
    },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });

  const numSet = new Set(numericColumnIds);
  const filteredRows = table.getFilteredRowModel().rows;
  const allRows = table.getRowModel().rows;
  const visibleRows = allRows.map((r) => r.original);
  const drawnRows = allRows.slice(0, rowLimit);
  const rowsLeft = allRows.length - drawnRows.length;
  const footer =
    typeof footerRow === "function" ? footerRow(visibleRows) : footerRow;

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative w-full md:max-w-xs">
          <Input
            ref={inputRef}
            type="text"
            value={globalFilter}
            onChange={(e) => setGlobalFilter(e.target.value)}
            placeholder={searchPlaceholder}
            icon={<Search />}
            end={
              globalFilter ? (
                <IconButton label="Clear filter" size="sm" onClick={() => setGlobalFilter("")}>
                  <X />
                </IconButton>
              ) : (
                <span className="max-md:hidden">
                  <kbd className="cv-kbd pointer-events-none mr-1.5">/</kbd>
                </span>
              )
            }
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {renderToolbar && renderToolbar(filteredRows.map((r) => r.original), table)}
          <span
            className={`text-sm text-ink-muted whitespace-nowrap ${
              renderCards ? "hidden md:inline" : ""
            }`}
          >
            {globalFilter
              ? `Showing ${filteredRows.length} of ${data.length}`
              : `${data.length} ${data.length === 1 ? "row" : "rows"}`}
          </span>
        </div>
      </div>

      {renderCards && <div className="md:hidden">{renderCards(visibleRows.slice(0, rowLimit), table)}</div>}
      <Card className={`${renderCards ? "hidden md:block" : ""} overflow-x-auto`} tabIndex={0} aria-label="Scrollable table">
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
                      className={`${isNum ? "num" : ""} ${idx === 0 && stickyFirstColumn ? "cv-sticky-col" : ""} ${
                        canSort ? "cursor-pointer select-none hover:text-ink" : ""
                      }`}
                    >
                      <span className="inline-flex items-center gap-1">
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        {sorted === "asc" && <ArrowUp className="w-3 h-3 text-accent" />}
                        {sorted === "desc" && (
                          <ArrowDown className="w-3 h-3 text-accent" />
                        )}
                      </span>
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {allRows.length === 0 ? (
              <tr>
                <td
                  colSpan={table.getVisibleLeafColumns().length}
                  className="text-center py-8 text-ink-muted"
                >
                  {/* Stays in view when the table is wider than a phone. */}
                  <div className="sticky left-4 mx-auto w-fit max-w-[calc(100vw-4rem)]">
                    {emptyMessage}
                  </div>
                </td>
              </tr>
            ) : (
              drawnRows.map((row) => {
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
                      className={onRowClick ? "mk-play cursor-pointer" : "mk-play"}
                    >
                      {row.getVisibleCells().map((cell, idx) => {
                        const isNum = numSet.has(cell.column.id);
                        return (
                          <td
                            key={cell.id}
                            className={`${isNum ? "num" : ""} ${idx === 0 && stickyFirstColumn ? "cv-sticky-col" : ""}`}
                          >
                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                          </td>
                        );
                      })}
                    </tr>
                    {expanded && renderExpandedRow && (
                      <tr className="cv-expanded-row">
                        <td colSpan={table.getVisibleLeafColumns().length}>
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
      </Card>
      {rowsLeft > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-3 text-sm text-ink-muted">
          <span>
            {drawnRows.length.toLocaleString("en-IN")} of {allRows.length.toLocaleString("en-IN")}{" "}
            rows shown
          </span>
          <Button size="sm" onClick={() => setRowLimit((n) => n + rowsAtOnce)}>
            Show {Math.min(rowsLeft, rowsAtOnce).toLocaleString("en-IN")} more
          </Button>
        </div>
      )}
    </div>
  );
}
