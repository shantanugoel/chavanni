import { AlertTriangle, ChevronDown, ChevronRight, Pencil, Plus, Search, Trash2 } from "lucide-react";
import React, { useEffect, useMemo, useRef, useState } from "react";
import type { components } from "../../api/schema";
import { panOptionLabel } from "../../lib/pan";
import { LedgerChart } from "../../charts/LedgerChart";
import { QualityBadge, QualityUiContext } from "../common/QualityBadge";
import type { QualityLike } from "../../lib/quality";
import { Money, ReturnBadge } from "../money/Money";
import { RightPanel } from "../shell/RightPanel";
import { ApiError, type Shortfall } from "../../lib/api";
import { todayIst } from "../../lib/istDate";
import { unmatchedSectionTitle } from "../../lib/unmatched";
import { ShortfallNotice } from "../common/ShortfallNotice";
import { TaxClassPanel } from "./TaxClassPanel";
import { Fmv2018Panel } from "./Fmv2018Panel";
import { CorporateActions } from "./CorporateActions";
import {
  beforeEpfTaxableStart,
  changedEventFields,
  derivedPriceHint,
  eventEditHint,
  eventFormValues,
  rupeesInput,
  type EventEditPayload,
  type EventFormValues,
} from "../../lib/eventEdit";

export type { EventEditPayload } from "../../lib/eventEdit";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];
type HoldingDto = components["schemas"]["HoldingDto"];
type RecentEventDto = components["schemas"]["RecentEventDto"];
type PanDto = components["schemas"]["PanDto"];
type InstrumentSearchDto = components["schemas"]["InstrumentSearchDto"];

/** Events whose purchase date can differ from the date the statement recorded them. */
export const ACQUIRED_ON_EVENT_TYPES = new Set(["OPENING_LOT", "TRANSFER_IN", "SWITCH_IN_MERGER"]);

/** Whether a stored event still lacks a real cost or purchase date. */
export function needsCostOrDate(ev: Pick<RecentEventDto, "quality_reasons">): boolean {
  return (ev.quality_reasons?.length ?? 0) > 0;
}

interface CostEntryFormProps {
  event: RecentEventDto;
  privacy: boolean;
  busy: boolean;
  onSubmit: (payload: EventEditPayload) => Promise<void>;
  onCancel: () => void;
}

/**
 * Lets the user enter what they paid and when, for units a statement listed without either.
 * Saves through the append-only event edit (a reversal plus a corrected row).
 */
export const CostEntryForm: React.FC<CostEntryFormProps> = ({ event, busy, onSubmit, onCancel }) => {
  const dateField = ACQUIRED_ON_EVENT_TYPES.has(event.event_type);
  const [cost, setCost] = useState(event.cost_known ? event.amount : "");
  const [charges, setCharges] = useState(event.cost_known ? event.fees : "0");
  const [acquiredOn, setAcquiredOn] = useState(event.acquired_on || "");
  const [err, setErr] = useState<string | null>(null);
  const units = Number.isFinite(Number(event.quantity)) ? Number(event.quantity).toLocaleString("en-IN", { maximumFractionDigits: 4 }) : event.quantity;
  const costHint = derivedPriceHint(cost, event.quantity);
  return (
    <form
      noValidate
      onSubmit={async (e) => {
        e.preventDefault();
        setErr(null);
        const payload: EventEditPayload = {};
        if (cost.trim()) {
          payload.amount = rupeesInput(cost);
          payload.fees = rupeesInput(charges.trim() ? charges : "0");
          payload.cost_known = true;
        }
        if (dateField && acquiredOn) payload.acquired_on = acquiredOn;
        if (Object.keys(payload).length === 0) {
          setErr("Enter the cost, the purchase date, or both.");
          return;
        }
        try {
          await onSubmit(payload);
        } catch (ex) {
          setErr(ex instanceof Error ? ex.message : "Failed to save cost and date");
        }
      }}
      className="p-2.5 rounded-[6px] border border-[var(--cv-warning)]/60 bg-[var(--cv-surface)] space-y-2 text-[12px]"
    >
      <div className="font-semibold">Enter cost &amp; purchase date</div>
      <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug">
        For the {units} units recorded on {event.trade_date} ({event.account_label}). Use the total you paid
        for all of them, from your contract notes or broker statement.
        {" "}Leave a field empty if you don't know it yet.
      </p>
      {err && (
        <div
          role="alert"
          className="p-2 rounded-[4px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)]"
        >
          {err}
        </div>
      )}
      <div className={`grid gap-1.5 ${dateField ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-2"}`}>
        {dateField && (
          <label className="space-y-0.5">
            <span className="block text-[11px] text-[var(--cv-ink-muted)]">Purchase date</span>
            <input
              type="date"
              value={acquiredOn}
              onChange={(e) => setAcquiredOn(e.target.value)}
              className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
            />
          </label>
        )}
        <label className="space-y-0.5">
          <span className="block text-[11px] text-[var(--cv-ink-muted)]">Total cost (₹)</span>
          <input
            type="text"
            inputMode="decimal"
            placeholder="e.g. 15000.00"
            value={cost}
            onChange={(e) => setCost(e.target.value)}
            className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
          />
        </label>
        <label className="space-y-0.5">
          <span className="block text-[11px] text-[var(--cv-ink-muted)]">Charges (₹)</span>
          <input
            type="text"
            inputMode="decimal"
            value={charges}
            onChange={(e) => setCharges(e.target.value)}
            className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
          />
        </label>
      </div>
      {costHint && (
        <p className="text-[11px] text-[var(--cv-ink-muted)]" aria-live="polite">
          {costHint}
        </p>
      )}
      <div className="flex items-center gap-2">
        <button
          type="submit"
          disabled={busy}
          className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold disabled:opacity-50"
        >
          {busy ? "Saving…" : "Save cost & date"}
        </button>
        <button type="button" onClick={onCancel} className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)]">
          Cancel
        </button>
      </div>
    </form>
  );
};

const SgbDetailsPanel: React.FC<{
  details: HoldingDetailResponse["holding"]["sgb_details"];
  privacy: boolean;
  onSubmit: (payload: Record<string, string>) => Promise<void>;
}> = ({ details, privacy, onSubmit }) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [issueDate, setIssueDate] = useState(details?.issue_date || "");
  const [maturityDate, setMaturityDate] = useState(details?.maturity_date || "");
  const [faceValue, setFaceValue] = useState(
    details?.face_value ? String(Number(details.face_value)) : ""
  );
  const [couponPct, setCouponPct] = useState(
    details?.coupon_pct ? String(Number(details.coupon_pct)) : ""
  );

  useEffect(() => {
    setIssueDate(details?.issue_date || "");
    setMaturityDate(details?.maturity_date || "");
    setFaceValue(details?.face_value ? String(Number(details.face_value)) : "");
    setCouponPct(details?.coupon_pct ? String(Number(details.coupon_pct)) : "");
    setErr(null);
  }, [details?.issue_date, details?.maturity_date, details?.face_value, details?.coupon_pct]);

  if (!details) return null;
  const canEdit = details.can_edit;
  const row = (label: string, value: React.ReactNode) => (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-[var(--cv-rule)] last:border-b-0">
      <span className="text-[11.5px] text-[var(--cv-ink-muted)]">{label}</span>
      <span className="font-mono-code text-[12px] text-right">{value}</span>
    </div>
  );
  return (
    <div className="p-2.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] space-y-2 text-[12px]">
      <div className="flex items-center justify-between gap-2">
        <h4 className="font-semibold text-[13px]">SGB details</h4>
        <span
          className={`px-1.5 py-0.5 rounded-[4px] text-[10px] font-semibold border ${
            details.from_builtin_table
              ? "border-[var(--cv-rule)] bg-[var(--cv-surface-raised)] text-[var(--cv-ink-muted)]"
              : "border-[var(--cv-warning)]/60 bg-[var(--cv-warning-soft)] text-[var(--cv-ink-muted)]"
          }`}
        >
          {details.from_builtin_table
            ? "From built-in table"
            : details.has_user_details
              ? "Entered by you"
              : "Details needed"}
        </span>
      </div>
      {details.series_name && (
        <div className="text-[11.5px] text-[var(--cv-ink-muted)]">
          {details.series_name}
          {details.nse_symbol ? ` · ${details.nse_symbol}` : ""}
        </div>
      )}
      {!canEdit ? (
        <div>
          {row("Issue date", details.issue_date || "—")}
          {row("Maturity date", details.maturity_date || "—")}
          {row(
            "Nominal issue price / g",
            details.face_value
              ? privacy
                ? "₹••••"
                : `₹${Number(details.face_value).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`
              : "—"
          )}
          {row("Coupon", details.coupon_pct ? `${details.coupon_pct}% p.a.` : "—")}
          <p className="mt-1.5 text-[11px] text-[var(--cv-ink-muted)] leading-snug">
            The issue price is the nominal price before the online discount, and is only the coupon
            base — it is never your purchase cost.
          </p>
          {details.source_issue && (
            <a
              href={details.source_issue}
              target="_blank"
              rel="noreferrer"
              className="mt-1 inline-block text-[11px] text-[var(--cv-accent)] underline break-all"
            >
              Source: {details.source_issue}
            </a>
          )}
        </div>
      ) : (
        <form
          noValidate
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setErr(null);
            try {
              await onSubmit({
                issue_date: issueDate.trim(),
                maturity_date: maturityDate.trim(),
                face_value: faceValue.trim(),
                coupon_pct: couponPct.trim(),
              });
            } catch (ex) {
              setErr(ex instanceof Error ? ex.message : "Failed to save SGB details");
            } finally {
              setBusy(false);
            }
          }}
          className="space-y-2"
        >
          <p className="text-[11px] text-[var(--cv-ink-muted)] leading-snug">
            This ISIN is not in the built-in tranche table. Enter its details; they are used for
            clean pricing, and the nominal issue price is never your purchase cost.
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            <label className="space-y-0.5">
              <span className="block text-[11px] text-[var(--cv-ink-muted)]">Issue date</span>
              <input
                type="date"
                value={issueDate}
                onChange={(e) => setIssueDate(e.target.value)}
                className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-[11px] text-[var(--cv-ink-muted)]">Maturity date</span>
              <input
                type="date"
                value={maturityDate}
                onChange={(e) => setMaturityDate(e.target.value)}
                className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                Nominal issue price / g (₹)
              </span>
              <input
                type="text"
                inputMode="decimal"
                value={faceValue}
                onChange={(e) => setFaceValue(e.target.value)}
                className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-[11px] text-[var(--cv-ink-muted)]">Coupon (% p.a., 0–20)</span>
              <input
                type="text"
                inputMode="decimal"
                value={couponPct}
                onChange={(e) => setCouponPct(e.target.value)}
                className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
              />
            </label>
          </div>
          {err && (
            <div
              role="alert"
              className="p-2 rounded-[4px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)]"
            >
              {err}
            </div>
          )}
          <button
            type="submit"
            disabled={busy}
            className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold disabled:opacity-50"
          >
            {busy ? "Saving…" : "Save SGB details"}
          </button>
        </form>
      )}
    </div>
  );
};

export interface ManualPrefill {
  kind: string;
  name: string;
  isin: string;
  ticker: string;
  price: string;
}

const EDIT_EVENT_TYPES = [
  "OPENING_LOT",
  "BUY",
  "SELL",
  "SWITCH_IN",
  "SWITCH_IN_MERGER",
  "SWITCH_OUT",
  "REDEMPTION",
  "DIVIDEND",
  "DIVIDEND_REINVEST",
  "INTEREST",
  "CONTRIBUTION",
  "WITHDRAWAL",
  "TRANSFER_IN",
  "TRANSFER_OUT",
  "SGB_ISSUE",
  "RSU_VEST",
];

export interface HoldingDetailPanelProps {
  detail: HoldingDetailResponse | null;
  selectedPan?: string;
  privacy: boolean;
  /** The backend's max days after today for a bonus's allotment date. */
  allotmentLeadDays: number;
  themeKey: string;
  onClose: () => void;
  onQuickAddTransaction: (holding: HoldingDto) => void;
  onCorporateActionsChanged: () => Promise<void>;
  onEditEvent: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onDeleteEvent: (eventId: number, confirmShortfall?: boolean) => Promise<void>;
  onRemoveInstrument: (instrumentId: number, ignoreFutureImports: boolean) => Promise<void>;
  /** Reload every figure after the fund's tax class is saved or removed. */
  onTaxClassChanged: () => Promise<void>;
  /** Open the bonus form prefilled from a statement bonus credit with this date (#125). */
  openBonusCreditDate?: string | null;
  onOpenedBonusCredit?: () => void;
  /** Save user-entered issue details for an SGB whose ISIN is not in the built-in table. */
  onSgbDetailsChanged: (instrumentId: number, payload: Record<string, string>) => Promise<void>;
  /** Open this transaction's edit form (a quality fix link from another screen). */
  editEventId?: number | null;
  onEditEventHandled?: () => void;
  /** Open the 31-Jan-2018 value form (from a fix link, for held or sold-out instruments). */
  openFmv?: boolean;
  onFmvOpenHandled?: () => void;
  /** Reload every figure after the 31-Jan-2018 value is saved or removed. */
  onFmvChanged: () => Promise<void>;
  pans?: PanDto[];
}

export const HoldingDetailPanel: React.FC<HoldingDetailPanelProps> = ({
  detail,
  selectedPan,
  privacy,
  allotmentLeadDays,
  themeKey,
  onClose,
  onQuickAddTransaction,
  onCorporateActionsChanged,
  onEditEvent,
  onDeleteEvent,
  onRemoveInstrument,
  onTaxClassChanged,
  openBonusCreditDate = null,
  onOpenedBonusCredit,
  onSgbDetailsChanged,
  editEventId = null,
  onEditEventHandled,
  openFmv = false,
  onFmvOpenHandled,
  onFmvChanged,
  pans,
}) => {
  const [editingEvId, setEditingEvId] = useState<number | null>(null);
  const [evDraft, setEvDraft] = useState<EventFormValues>({
    event_type: "BUY",
    trade_date: "",
    quantity: "",
    price: "",
    amount: "",
    fees: "0",
    employee_amount: "",
    employer_amount: "",
    taxable_corpus: "",
  });
  const [confirmDeleteEvId, setConfirmDeleteEvId] = useState<number | null>(null);
  const [costEntryEvId, setCostEntryEvId] = useState<number | null>(null);
  const [dangerOpen, setDangerOpen] = useState(false);
  const [removeConfirmOpen, setRemoveConfirmOpen] = useState(false);
  const [ignoreOnImport, setIgnoreOnImport] = useState(true);
  const [mutBusy, setMutBusy] = useState(false);
  const [mutErr, setMutErr] = useState<string | null>(null);
  const [editShortfall, setEditShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null>(null);
  const [deleteShortfall, setDeleteShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
    eventId: number;
  } | null>(null);
  const [panelBonusCreditDate, setPanelBonusCreditDate] = useState<string | null>(null);
  const taxClassRef = useRef<HTMLDivElement | null>(null);
  const fmvRef = useRef<HTMLDivElement | null>(null);
  const [fmvEditSignal, setFmvEditSignal] = useState(0);

  useEffect(() => {
    setEditingEvId(null);
    setConfirmDeleteEvId(null);
    setCostEntryEvId(null);
    setDangerOpen(false);
    setRemoveConfirmOpen(false);
    setPanelBonusCreditDate(null);
    setIgnoreOnImport(true);
    setMutErr(null);
    setEditShortfall(null);
    setDeleteShortfall(null);
  }, [detail?.holding.instrument_id]);

  useEffect(() => {
    if (!detail || editEventId === null) return;
    const ev = detail.events.find((e) => e.id === editEventId);
    if (!ev) return;
    setMutErr(null);
    setCostEntryEvId(null);
    setEditShortfall(null);
    setEditingEvId(ev.id);
    setEvDraft(eventFormValues(ev));
    onEditEventHandled?.();
  }, [detail, editEventId, onEditEventHandled]);

  useEffect(() => {
    if (!detail || !openFmv) return;
    setMutErr(null);
    setCostEntryEvId(null);
    setEditingEvId(null);
    fmvRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
    setFmvEditSignal((n) => n + 1);
    onFmvOpenHandled?.();
  }, [detail, openFmv, onFmvOpenHandled]);

  // Any change to the edit form while a shortfall notice is open clears the notice, so
  // confirming can never submit an older payload.
  useEffect(() => {
    setEditShortfall(null);
  }, [evDraft]);

  const unmatchedSales = detail?.holding.unmatched_sales ?? [];
  const isSoldOut =
    detail !== null &&
    Number(detail.holding.units) === 0 &&
    Number(detail.holding.pending_bonus_units || 0) === 0;
  const fmvMissing = (d: HoldingDetailResponse): boolean =>
    (d.holding.quality.reasons ?? []).some((r) => r.code === "fmv_2018_missing") ||
    d.lots.some((l) => (l.quality.reasons ?? []).some((r) => r.code === "fmv_2018_missing"));

  const canHandlePanelFix = (q: QualityLike): boolean => {
    if (!detail) return false;
    const codes = new Set((q.reasons ?? []).map((r) => r.code));
    if (codes.has("cost_unknown") || codes.has("purchase_date_unknown")) {
      return detail.lots.some(
        (l) =>
          l.event_id !== null &&
          (l.quality.reasons ?? []).some(
            (r) => r.code === "cost_unknown" || r.code === "purchase_date_unknown"
          )
      );
    }
    if (codes.has("classification_guessed")) {
      return detail.holding.kind === "mutual_fund" || detail.holding.kind === "etf";
    }
    if (codes.has("disposal_value_unknown")) {
      return detail.events.some(
        (e) => e.event_type === "TRANSFER_OUT" && Number(e.amount) === 0
      );
    }
    if (codes.has("bonus_stripping")) {
      return (detail.bonus_credit_prefills ?? []).length > 0;
    }
    if (codes.has("epf_employee_amount_missing")) {
      const reason = (q.reasons ?? []).find((r) => r.code === "epf_employee_amount_missing");
      const match = reason?.link_path?.match(/[?&]edit_event=(\d+)/);
      return match ? detail.events.some((e) => e.id === Number(match[1])) : true;
    }
    if (codes.has("fmv_2018_missing")) {
      return detail.fmv_2018_applicable || detail.fmv_2018_01_31 !== null || fmvMissing(detail);
    }
    return false;
  };
  const handlePanelFix = (q: QualityLike): boolean => {
    if (!detail) return false;
    const codes = new Set((q.reasons ?? []).map((r) => r.code));
    if (codes.has("cost_unknown") || codes.has("purchase_date_unknown")) {
      const lot = detail.lots.find(
        (l) =>
          l.event_id !== null &&
          (l.quality.reasons ?? []).some(
            (r) => r.code === "cost_unknown" || r.code === "purchase_date_unknown"
          )
      );
      if (lot?.event_id != null) {
        setMutErr(null);
        setEditingEvId(null);
        setCostEntryEvId(lot.event_id);
        return true;
      }
      return false;
    }
    if (codes.has("classification_guessed")) {
      if (detail.holding.kind !== "mutual_fund" && detail.holding.kind !== "etf") return false;
      taxClassRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
      (taxClassRef.current as HTMLElement | null)?.focus();
      return true;
    }
    if (codes.has("disposal_value_unknown")) {
      const ev = detail.events.find(
        (e) => e.event_type === "TRANSFER_OUT" && Number(e.amount) === 0
      );
      if (!ev) return false;
      setMutErr(null);
      setCostEntryEvId(null);
      setEditingEvId(ev.id);
      setEvDraft(eventFormValues(ev));
      return true;
    }
    if (codes.has("bonus_stripping")) {
      if ((detail.bonus_credit_prefills ?? []).length === 0) return false;
      const match = /[?&]bonus_credit=([^&]+)/.exec(q.link_path ?? "");
      setPanelBonusCreditDate(match ? decodeURIComponent(match[1]) : null);
      return true;
    }
    if (codes.has("epf_employee_amount_missing")) {
      const reason = (q.reasons ?? []).find((r) => r.code === "epf_employee_amount_missing");
      const match = reason?.link_path?.match(/[?&]edit_event=(\d+)/);
      const ev = match ? detail.events.find((e) => e.id === Number(match[1])) : undefined;
      if (!ev) return false;
      setMutErr(null);
      setCostEntryEvId(null);
      setEditingEvId(ev.id);
      setEvDraft(eventFormValues(ev));
      return true;
    }
    if (codes.has("fmv_2018_missing")) {
      fmvRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
      (fmvRef.current as HTMLElement | null)?.focus();
      setFmvEditSignal((n) => n + 1);
      return true;
    }
    return false;
  };
  const panelQualityUi = {
    privacy,
    fix: (q: QualityLike, _path: string) => handlePanelFix(q),
    hideLink: (q: QualityLike) => !canHandlePanelFix(q),
  };
  const detailPriceOption = useMemo(() => {
    const hist = detail?.price_history || [];
    return (tokens: ReturnType<typeof import("../../charts/theme").readChartTokens>) => {
      const areaGrad = {
        type: "linear" as const,
        x: 0,
        y: 0,
        x2: 0,
        y2: 1,
        colorStops: [
          { offset: 0, color: tokens.isDark ? "rgba(56,178,150,0.2)" : "rgba(15,92,77,0.16)" },
          { offset: 1, color: tokens.isDark ? "rgba(56,178,150,0.0)" : "rgba(15,92,77,0.0)" },
        ],
      };
      return {
        tooltip: {
          trigger: "axis" as const,
          backgroundColor: tokens.surfaceRaised,
          borderColor: tokens.rule,
          textStyle: { color: tokens.ink, fontSize: 12 },
          ...(privacy ? { valueFormatter: () => "₹ •••••" } : {}),
        },
        grid: { left: 48, right: 12, top: 12, bottom: 24 },
        xAxis: {
          type: "category" as const,
          data: hist.map((p) => p.as_of),
          axisLabel: { color: tokens.inkMuted, fontSize: 10 },
        },
        yAxis: {
          type: "value" as const,
          scale: true,
          axisLabel: {
            color: tokens.inkMuted,
            fontSize: 10,
            ...(privacy ? { formatter: () => "₹••••" } : {}),
          },
          splitLine: { lineStyle: { color: tokens.rule, type: "dashed" as const } },
        },
        series: [
          {
            name: "Price / NAV",
            type: "line" as const,
            showSymbol: false,
            lineStyle: { color: tokens.accent, width: 2 },
            areaStyle: { color: areaGrad },
            data: hist.map((p) => Number(p.price)),
          },
        ],
      };
    };
  }, [detail, privacy]);

  return (
    <QualityUiContext.Provider value={panelQualityUi}>
    <RightPanel
      open={detail !== null}
      title={detail?.holding.name || ""}
      subtitle={
        detail
          ? `${detail.holding.kind.toUpperCase()} · ${
              detail.holding.isin || detail.holding.ticker || "Manual"
            }`
          : undefined
      }
      onClose={onClose}
    >
      {detail && (
        <div className="space-y-4 text-[13px]">
          <div className="grid grid-cols-2 gap-3 p-3.5 rounded-[8px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]">
            <div className="space-y-0.5">
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Market value
              </div>
              <div className="text-[16px] font-semibold">
                {isSoldOut ? (
                  <span className="text-[var(--cv-ink-muted)]" title="No units held">
                    —
                  </span>
                ) : detail.holding.market_value === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Market value" compact />
                  </span>
                ) : (
                  <Money value={detail.holding.market_value} privacy={privacy} decimals={2} />
                )}
              </div>
            </div>
            <div className="space-y-0.5">
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Unrealized P&amp;L
              </div>
              <div className="text-[14px] font-semibold">
                {isSoldOut ? (
                  <span className="text-[var(--cv-ink-muted)]" title="No units held">
                    —
                  </span>
                ) : detail.holding.unrealized_gain === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Unrealized P&L" compact />
                  </span>
                ) : (
                  <Money
                    value={detail.holding.unrealized_gain}
                    privacy={privacy}
                    decimals={2}
                    signed
                    showArrow
                    pct={detail.holding.unrealized_gain_pct}
                  />
                )}
              </div>
            </div>
            <div className="space-y-0.5">
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                Cost basis
              </div>
              <div className="text-[13px] font-medium">
                {isSoldOut ? (
                  <span className="text-[var(--cv-ink-muted)]" title="No units held">
                    —
                  </span>
                ) : detail.holding.cost_basis === null ? (
                  <span className="inline-flex items-center gap-1">
                    <Money value={null} privacy={privacy} decimals={2} />
                    <QualityBadge quality={detail.holding.quality} subject="Cost basis" compact />
                  </span>
                ) : (
                  <Money value={detail.holding.cost_basis} privacy={privacy} decimals={2} />
                )}
              </div>
            </div>
            <div className="space-y-0.5">
              <div className="text-[11px] uppercase tracking-wider font-semibold text-[var(--cv-ink-muted)]">
                XIRR Return
              </div>
              <div className="whitespace-nowrap">
                <ReturnBadge
                  kind="XIRR"
                  ratePct={detail.holding.xirr_pct}
                  annualised={detail.holding.xirr_annualised}
                  leftOutNote={detail.holding.xirr_note}
                  compact
                />
              </div>
            </div>
          </div>



          {detail.holding.kind === "sgb" && (
            <SgbDetailsPanel
              details={detail.holding.sgb_details}
              privacy={privacy}
              onSubmit={(payload) =>
                onSgbDetailsChanged(detail.holding.instrument_id, payload)
              }
            />
          )}

          {Number(detail.holding.bonus_stripping_adjustment ?? "0") > 0 && (
            <div
              role="note"
              className="p-2.5 rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12px] text-[var(--cv-ink)] space-y-1"
            >
              <div className="font-semibold text-[var(--cv-warning)]">
                Bonus-stripping adjustment{" "}
                <Money
                  value={detail.holding.bonus_stripping_adjustment}
                  privacy={privacy}
                  decimals={2}
                />
              </div>
              <p className="text-[var(--cv-ink-muted)] leading-snug">
                Paid cost stays <Money value={detail.holding.cost_basis} privacy={privacy} decimals={2} />.
                Tax cost is <Money value={detail.holding.tax_cost_basis} privacy={privacy} decimals={2} />,
                which includes the ignored loss added to the bonus units.
              </p>
              {detail.holding.bonus_stripping_note && (
                <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug">
                  {detail.holding.bonus_stripping_note}
                </p>
              )}
            </div>
          )}

          {detail.pending_bonus.length > 0 && (
            <div
              role="note"
              className="p-2.5 rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12px] text-[var(--cv-ink)] space-y-1"
            >
              <div className="font-semibold text-[var(--cv-warning)]">
                {detail.holding.pending_bonus_note || "Bonus shares not credited yet"}
              </div>
              <ul className="space-y-0.5">
                {detail.pending_bonus.map((due) => (
                  <li key={`${due.action_id}-${due.account_label}`}>
                    {due.note}
                    <span className="block text-[11.5px] text-[var(--cv-ink-muted)]">{due.account_label}</span>
                  </li>
                ))}
              </ul>
              <p className="text-[11.5px] text-[var(--cv-ink-muted)] leading-snug">
                Their value is counted from the ex-date at today's price, because the price already
                reflects the bonus. The units are added on the allotment date.
              </p>
            </div>
          )}

          {(detail.holding.kind === "mutual_fund" || detail.holding.kind === "etf") && (
            <div ref={taxClassRef} tabIndex={-1} className="outline-none">
              <TaxClassPanel
                instrumentId={detail.holding.instrument_id}
                privacy={privacy}
                pans={pans}
                selectedPan={selectedPan}
                onChanged={onTaxClassChanged}
              />
            </div>
          )}

          {unmatchedSales.length > 0 && (
            <div
              role="note"
              className="p-2.5 rounded-[6px] border border-[var(--cv-warning)]/50 bg-[var(--cv-warning-soft)] text-[12px] text-[var(--cv-ink)] space-y-1"
            >
              <div className="font-semibold text-[var(--cv-warning)] flex flex-wrap items-center gap-2">
                <span>
                  {unmatchedSectionTitle(unmatchedSales)} ({unmatchedSales.length})
                </span>
                <QualityBadge quality={detail.holding.quality} subject={detail.holding.name} compact />
              </div>
              <ul className="space-y-1">
                {unmatchedSales.map((sale) => (
                  <li key={sale.event_id}>
                    <span className="font-mono-code">{sale.sell_date}</span> ·{" "}
                    {Number(sale.units).toLocaleString("en-IN", {
                      maximumFractionDigits: 4,
                    })}{" "}
                    units ({sale.event_type}) · {sale.account_label}
                    <span className="block text-[11.5px] text-[var(--cv-ink-muted)]">
                      {sale.cause}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <button
            type="button"
            onClick={() => onQuickAddTransaction(detail.holding)}
            className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-[6px] border border-[var(--cv-accent)]/50 bg-[var(--cv-accent-soft)] text-[var(--cv-accent)] text-[12px] font-semibold hover:bg-[var(--cv-accent)] hover:text-[var(--cv-accent-ink)] transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Record transaction for this holding</span>
          </button>

          {(detail.fmv_2018_applicable ||
            detail.fmv_2018_01_31 !== null ||
            fmvMissing(detail)) && (
            <div ref={fmvRef} tabIndex={-1} className="outline-none">
              <Fmv2018Panel
                instrumentId={detail.holding.instrument_id}
                fmv={detail.fmv_2018_01_31}
                sourceLabel={detail.fmv_2018_source_label ?? null}
                enteredByUser={detail.fmv_2018_entered_by_user}
                privacy={privacy}
                canEnter={detail.fmv_2018_applicable || fmvMissing(detail)}
                splitOn={detail.fmv_2018_split ?? null}
                editSignal={fmvEditSignal}
                onChanged={onFmvChanged}
              />
            </div>
          )}

          {detail.price_history.length > 1 && (
            <LedgerChart
              title="Price / NAV history"
              ariaSummary="Historical price chart"
              height={170}
              themeKey={`${themeKey}-${privacy}`}
              buildOption={detailPriceOption}
              tableHeaders={["Date", "Price (₹)", "Source"]}
              tableRows={detail.price_history
                .slice(-20)
                .reverse()
                .map((p) => [p.as_of, privacy ? "₹ •••••" : p.price, p.source])}
            />
          )}

          <CorporateActions
            instrumentId={detail.holding.instrument_id}
            actions={detail.corporate_actions}
            canAdd={
              detail.holding.kind === "equity" ||
              detail.holding.kind === "etf" ||
              detail.holding.kind === "mutual_fund"
            }
            wholeUnits={detail.holding.kind === "equity" || detail.holding.kind === "etf"}
            allotmentLeadDays={allotmentLeadDays}
            selectedPan={selectedPan}
            privacy={privacy}
            bonusCreditPrefills={detail.bonus_credit_prefills ?? []}
            bonusCreditNotes={detail.bonus_credit_notes ?? []}
            openBonusCreditDate={openBonusCreditDate ?? panelBonusCreditDate}
            onOpenedBonusCredit={() => {
              setPanelBonusCreditDate(null);
              onOpenedBonusCredit?.();
            }}
            onChanged={onCorporateActionsChanged}
          />

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <h4 className="font-semibold text-[13px]">Open FIFO lots ({detail.lots.length})</h4>
            </div>

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-x-auto">
              <table className="cv-ledger-table cv-ledger-table-compact">
                <thead>
                  <tr>
                    <th>Acq</th>
                    <th className="num">Units</th>
                    <th className="num">Cost</th>
                    <th>Term</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.lots.map((l) => (
                    <tr key={`${l.account_id}-${l.lot_id}`}>
                      <td className="font-mono-code text-[11px]">
                        {l.acq_date ?? (
                          <span title={l.recorded_on ? `Recorded on ${l.recorded_on}` : undefined}>
                            <span className="font-sans text-[var(--cv-ink-muted)]">Unknown</span>
                            {l.recorded_on && (
                              <span className="block text-[10px] text-[var(--cv-ink-muted)]">held by {l.recorded_on}</span>
                            )}
                          </span>
                        )}
                      </td>
                      <td className="num">
                        {Number.isFinite(Number(l.remaining_units))
                          ? Number(l.remaining_units).toFixed(3)
                          : l.remaining_units}
                      </td>
                      <td className="num">
                        {l.remaining_cost === null ? (
                          <span className="text-[var(--cv-ink-muted)]">—</span>
                        ) : (
                          <>
                            <Money value={l.remaining_cost} privacy={privacy} decimals={2} />
                            {Number(l.bonus_stripping_adjustment ?? "0") > 0 && (
                              <span className="block text-[10px] text-[var(--cv-ink-muted)]">
                                paid <Money value={l.paid_remaining_cost} privacy={privacy} decimals={2} />
                                {" + "}adj.{" "}
                                <Money value={l.bonus_stripping_adjustment} privacy={privacy} decimals={2} />
                              </span>
                            )}
                          </>
                        )}
                        {l.event_id !== null && (!l.cost_known || !l.acquired_known) && (
                          <button
                            type="button"
                            onClick={() => {
                              setMutErr(null);
                              setEditingEvId(null);
                              setCostEntryEvId(l.event_id ?? null);
                            }}
                            className="block ml-auto mt-0.5 text-[11px] font-semibold text-[var(--cv-accent)] hover:underline whitespace-nowrap"
                          >
                            Enter cost &amp; date
                          </button>
                        )}
                      </td>
                      <td>
                        <div className="flex flex-wrap items-center gap-1">
                          {l.term_status ? (
                            <span
                              className={`px-1.5 py-0.5 text-[10px] font-semibold rounded-[3px] ${
                                l.term_status === "LTCG"
                                  ? "bg-[var(--cv-gain-soft)] text-[var(--cv-gain)]"
                                  : "bg-[var(--cv-surface-sunken)] text-[var(--cv-ink-muted)]"
                              }`}
                            >
                              {l.term_status}
                            </span>
                          ) : (
                            <span
                              className="text-[10.5px] text-[var(--cv-ink-muted)]"
                              title={l.rule_note ? "Needs a price and a known cost" : "Needs the purchase date"}
                            >
                              Unknown
                            </span>
                          )}
                          <QualityBadge
                            quality={l.quality}
                            subject={`${l.instrument_name} lot`}
                            compact
                          />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {costEntryEvId !== null &&
            (() => {
              const ev = detail.events.find((e) => e.id === costEntryEvId);
              if (!ev) return null;
              return (
                <CostEntryForm
                  key={ev.id}
                  event={ev}
                  privacy={privacy}
                  busy={mutBusy}
                  onCancel={() => {
                    setMutErr(null);
                    setCostEntryEvId(null);
                  }}
                  onSubmit={async (payload) => {
                    setMutBusy(true);
                    try {
                      await onEditEvent(ev.id, payload);
                      setCostEntryEvId(null);
                    } finally {
                      setMutBusy(false);
                    }
                  }}
                />
              );
            })()}

          <div className="space-y-1.5">
            <h4 className="font-semibold text-[13px]">Transactions ({detail.events.length})</h4>
            {mutErr && (
              <div
                role="alert"
                className="p-2 rounded-[5px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]"
              >
                {mutErr}
              </div>
            )}
            {deleteShortfall && (
              <ShortfallNotice
                shortfalls={deleteShortfall.shortfalls}
                message={deleteShortfall.message}
                busy={mutBusy}
                confirmLabel="Delete anyway"
                onConfirm={async () => {
                  setMutBusy(true);
                  setMutErr(null);
                  try {
                    await onDeleteEvent(deleteShortfall.eventId, true);
                    setDeleteShortfall(null);
                    setConfirmDeleteEvId(null);
                  } catch (err) {
                    setMutErr(
                      err instanceof Error ? err.message : "Failed to delete event"
                    );
                  } finally {
                    setMutBusy(false);
                  }
                }}
                onCancel={() => setDeleteShortfall(null)}
              />
            )}

            {editingEvId !== null &&
              (() => {
                const original = detail.events.find((e) => e.id === editingEvId);
                const hint = original
                  ? eventEditHint(eventFormValues(original), evDraft)
                  : null;
                return (
                  <form
                    noValidate
                    onSubmit={async (e) => {
                      e.preventDefault();
                      setMutBusy(true);
                      setMutErr(null);
                      setEditShortfall(null);
                      const payload = original
                        ? changedEventFields(eventFormValues(original), evDraft)
                        : evDraft;
                      try {
                        await onEditEvent(editingEvId, payload);
                        setEditingEvId(null);
                      } catch (err) {
                        if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
                          setEditShortfall({
                            shortfalls: err.shortfalls,
                            message: err.message,
                            eventId: editingEvId,
                          });
                        } else {
                          setMutErr(
                            err instanceof Error ? err.message : "Failed to update transaction"
                          );
                        }
                      } finally {
                        setMutBusy(false);
                      }
                    }}
                    className="p-2.5 rounded-[6px] border border-[var(--cv-accent)] bg-[var(--cv-surface)] space-y-2 text-[12px]"
                  >
                    <div className="font-semibold">Edit transaction #{editingEvId}</div>
                    <div className="grid grid-cols-2 gap-x-2 gap-y-1.5">
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                          Event type
                        </span>
                        <select
                          value={evDraft.event_type}
                          onChange={(e) => setEvDraft({ ...evDraft, event_type: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        >
                          {EDIT_EVENT_TYPES.map((t) => (
                            <option key={t} value={t}>
                              {t}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                          Trade date
                        </span>
                        <input
                          type="date"
                          required
                          value={evDraft.trade_date}
                          onChange={(e) => setEvDraft({ ...evDraft, trade_date: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">Units</span>
                        <input
                          type="text"
                          required
                          placeholder="Units"
                          value={evDraft.quantity}
                          onChange={(e) => setEvDraft({ ...evDraft, quantity: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">Price</span>
                        <input
                          type="text"
                          required
                          placeholder="Price"
                          value={evDraft.price}
                          onChange={(e) => setEvDraft({ ...evDraft, price: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">Amount</span>
                        <input
                          type="text"
                          required
                          placeholder="Amount"
                          value={evDraft.amount}
                          onChange={(e) => setEvDraft({ ...evDraft, amount: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        />
                      </label>
                      <label className="block space-y-0.5">
                        <span className="block text-[11px] text-[var(--cv-ink-muted)]">Fees</span>
                        <input
                          type="text"
                          required
                          placeholder="Fees"
                          value={evDraft.fees}
                          onChange={(e) => setEvDraft({ ...evDraft, fees: e.target.value })}
                          className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                        />
                      </label>
                      {detail.holding.kind === "epf" && evDraft.event_type === "CONTRIBUTION" && (
                        <>
                          <label className="block space-y-0.5">
                            <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                              Employee amount (₹)
                            </span>
                            <input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional"
                              value={evDraft.employee_amount}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, employee_amount: e.target.value })
                              }
                              className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                            />
                          </label>
                          <label className="block space-y-0.5">
                            <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                              Employer amount (₹)
                            </span>
                            <input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional"
                              value={evDraft.employer_amount}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, employer_amount: e.target.value })
                              }
                              className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                            />
                          </label>
                          <p className="col-span-2 text-[11px] text-[var(--cv-ink-muted)]">
                            Employee + employer must add up to the total amount. Leave both empty
                            if unknown; the interest split will be marked estimated.
                          </p>
                        </>
                      )}
                      {detail.holding.kind === "epf" && evDraft.event_type === "OPENING_LOT" && (
                        <>
                          <label className="block space-y-0.5">
                            <span className="block text-[11px] text-[var(--cv-ink-muted)]">
                              Part of this balance in the taxable account (₹)
                            </span>
                            <input
                              type="text"
                              inputMode="decimal"
                              placeholder="Optional; leave blank if unknown"
                              value={evDraft.taxable_corpus}
                              onChange={(e) =>
                                setEvDraft({ ...evDraft, taxable_corpus: e.target.value })
                              }
                              className="w-full px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface-raised)]"
                            />
                          </label>
                          <p className="col-span-2 text-[11px] text-[var(--cv-ink-muted)]">
                            {beforeEpfTaxableStart(evDraft.trade_date)
                              ? "An opening balance before 1 April 2021 is all non-taxable."
                              : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
                          </p>
                        </>
                      )}
                    </div>
                    {hint && (
                      <p className="text-[11px] text-[var(--cv-ink-muted)]" aria-live="polite">
                        {hint}
                      </p>
                    )}
                    {editShortfall && editShortfall.eventId === editingEvId && (
                      <ShortfallNotice
                        shortfalls={editShortfall.shortfalls}
                        message={editShortfall.message}
                        busy={mutBusy}
                        confirmLabel="Record anyway"
                        onConfirm={async () => {
                          setMutBusy(true);
                          setMutErr(null);
                          try {
                            const payload: EventEditPayload = original
                              ? {
                                  ...changedEventFields(eventFormValues(original), evDraft),
                                  confirm_shortfall: true,
                                }
                              : { ...evDraft, confirm_shortfall: true };
                            await onEditEvent(editShortfall.eventId, payload);
                            setEditShortfall(null);
                            setEditingEvId(null);
                          } catch (err) {
                            setMutErr(
                              err instanceof Error ? err.message : "Failed to update transaction"
                            );
                          } finally {
                            setMutBusy(false);
                          }
                        }}
                        onCancel={() => setEditShortfall(null)}
                      />
                    )}
                    <div className="flex items-center gap-2">
                      <button
                        type="submit"
                        disabled={mutBusy}
                        className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-accent)] text-[var(--cv-accent-ink)] font-semibold disabled:opacity-50"
                      >
                        {mutBusy ? "Saving…" : "Save changes"}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setMutErr(null);
                          setEditShortfall(null);
                          setEditingEvId(null);
                        }}
                        className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)]"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                );
              })()}

            <div className="border border-[var(--cv-rule)] rounded-[6px] overflow-auto max-h-[300px]">
              <table className="cv-ledger-table cv-ledger-table-compact">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Type</th>
                    <th className="num">Qty</th>
                    <th className="num">Amount</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.events.map((ev) => (
                    <tr key={ev.id}>
                      <td className="font-mono-code text-[11px]">{ev.trade_date}</td>
                      <td className="text-[11px]">{ev.event_type}</td>
                      <td className="num">
                        <span className="inline-flex flex-col items-end">
                          <span>
                            {Number.isFinite(Number(ev.quantity))
                              ? Number(ev.quantity).toFixed(3)
                              : ev.quantity}
                          </span>
                          {ev.statement_note && (
                            <span className="text-[10px] text-[var(--cv-ink-muted)] text-right max-w-[180px] whitespace-normal leading-tight">
                              {ev.statement_note}
                            </span>
                          )}
                        </span>
                      </td>
                      <td className="num">
                        <span className="inline-flex flex-col items-end gap-0.5">
                          {ev.cost_known ? (
                            <Money value={ev.amount} privacy={privacy} decimals={2} />
                          ) : (
                            <span className="text-[var(--cv-ink-muted)]">—</span>
                          )}
                          <QualityBadge
                            quality={ev.quality}
                            subject={`${ev.event_type} on ${ev.trade_date}`}
                            compact
                          />
                        </span>
                      </td>
                      <td>
                        {confirmDeleteEvId === ev.id ? (
                          <span className="inline-flex items-center gap-1 text-[11px]">
                            <button
                              type="button"
                              disabled={mutBusy}
                              onClick={async () => {
                                setMutBusy(true);
                                setMutErr(null);
                                setDeleteShortfall(null);
                                try {
                                  await onDeleteEvent(ev.id);
                                  setConfirmDeleteEvId(null);
                                } catch (err) {
                                  if (
                                    err instanceof ApiError &&
                                    err.status === 409 &&
                                    err.shortfalls.length > 0
                                  ) {
                                    setConfirmDeleteEvId(null);
                                    setDeleteShortfall({
                                      shortfalls: err.shortfalls,
                                      message: err.message,
                                      eventId: ev.id,
                                    });
                                  } else {
                                    setMutErr(
                                      err instanceof Error ? err.message : "Failed to delete event"
                                    );
                                  }
                                } finally {
                                  setMutBusy(false);
                                }
                              }}
                              className="px-1.5 py-0.5 rounded-[3px] bg-[var(--cv-error)] text-white font-semibold"
                            >
                              Delete
                            </button>
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteEvId(null)}
                              className="text-[var(--cv-ink-muted)] hover:underline"
                            >
                              No
                            </button>
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5">
                            {needsCostOrDate(ev) && (
                              <button
                                type="button"
                                onClick={() => {
                                  setMutErr(null);
                                  setEditingEvId(null);
                                  setConfirmDeleteEvId(null);
                                  setCostEntryEvId(ev.id);
                                }}
                                className="text-[11px] font-semibold text-[var(--cv-accent)] hover:underline whitespace-nowrap"
                              >
                                Enter cost
                              </button>
                            )}
                            <button
                              type="button"
                              aria-label={`Edit transaction ${ev.id}`}
                              title="Edit transaction"
                              onClick={() => {
                                setMutErr(null);
                                setEditShortfall(null);
                                setConfirmDeleteEvId(null);
                                setCostEntryEvId(null);
                                setEditingEvId(ev.id);
                                setEvDraft(eventFormValues(ev));
                              }}
                              className="text-[var(--cv-ink-muted)] hover:text-[var(--cv-accent)]"
                            >
                              <Pencil className="w-3.5 h-3.5" />
                            </button>
                            <button
                              type="button"
                              aria-label={`Delete transaction ${ev.id}`}
                              title="Delete transaction"
                              onClick={() => {
                                setEditingEvId(null);
                                setConfirmDeleteEvId(ev.id);
                              }}
                              className="text-[var(--cv-ink-muted)] hover:text-[var(--cv-loss)]"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Collapsible Danger Zone */}
          <div className="pt-2 border-t border-[var(--cv-rule)] space-y-2">
            <button
              type="button"
              onClick={() => setDangerOpen((v) => !v)}
              className="flex items-center gap-1.5 text-[12px] font-semibold text-[var(--cv-ink-muted)] hover:text-[var(--cv-loss)]"
            >
              {dangerOpen ? (
                <ChevronDown className="w-3.5 h-3.5" />
              ) : (
                <ChevronRight className="w-3.5 h-3.5" />
              )}
              <span>Danger zone · Remove holding</span>
            </button>

            {dangerOpen &&
              (!removeConfirmOpen ? (
                <button
                  type="button"
                  onClick={() => setRemoveConfirmOpen(true)}
                  className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-[6px] border border-[var(--cv-loss)] text-[var(--cv-loss)] text-[12px] font-semibold hover:bg-[var(--cv-loss-soft)]"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Remove holding &amp; all transactions</span>
                </button>
              ) : (
                <div className="p-2.5 rounded-[6px] border border-[var(--cv-loss)] bg-[var(--cv-loss-soft)] space-y-2 text-[12px]">
                  <div className="font-semibold flex items-center gap-1.5 text-[var(--cv-loss)]">
                    <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                    <span>
                      Remove all {detail.events.length} transaction
                      {detail.events.length === 1 ? "" : "s"} for {detail.holding.name}?
                    </span>
                  </div>
                  <p className="text-[11px] text-[var(--cv-ink-muted)]">
                    Clears this holding{selectedPan ? " for the PAN in scope" : ""} from
                    calculations and reconciliation snapshots using append-only REVERSAL records.
                  </p>
                  <label className="flex items-center gap-1.5 text-[11px]">
                    <input
                      type="checkbox"
                      checked={ignoreOnImport}
                      onChange={(e) => setIgnoreOnImport(e.target.checked)}
                    />
                    <span>Ignore in future CAS / broker imports</span>
                  </label>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={mutBusy}
                      onClick={async () => {
                        setMutBusy(true);
                        setMutErr(null);
                        try {
                          await onRemoveInstrument(detail.holding.instrument_id, ignoreOnImport);
                          setRemoveConfirmOpen(false);
                        } catch (err) {
                          setMutErr(
                            err instanceof Error ? err.message : "Failed to remove holding"
                          );
                        } finally {
                          setMutBusy(false);
                        }
                      }}
                      className="px-2.5 py-1 rounded-[5px] bg-[var(--cv-loss)] text-white font-semibold disabled:opacity-50"
                    >
                      {mutBusy ? "Removing…" : `Remove all ${detail.events.length}`}
                    </button>
                    <button
                      type="button"
                      onClick={() => setRemoveConfirmOpen(false)}
                      className="px-2 py-1 rounded-[5px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ))}
          </div>
        </div>
      )}
    </RightPanel>
    </QualityUiContext.Provider>
  );
};

export interface ManualEventPanelProps {
  open: boolean;
  pans: PanDto[];
  prefill?: ManualPrefill | null;
  privacy?: boolean;
  onClose: () => void;
  onAddManualEvent: (payload: Record<string, string | boolean>) => Promise<void>;
}

export const ManualEventPanel: React.FC<ManualEventPanelProps> = ({
  open,
  pans,
  prefill = null,
  privacy = false,
  onClose,
  onAddManualEvent,
}) => {
  const [busy, setBusy] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [manualShortfall, setManualShortfall] = useState<{
    shortfalls: Shortfall[];
    message: string;
  } | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<InstrumentSearchDto[]>([]);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [customPanMode, setCustomPanMode] = useState(false);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const [mForm, setMForm] = useState({
    pan: pans[0]?.pan || "",
    kind: "equity",
    name: "",
    ticker: "",
    isin: "",
    event_type: "BUY",
    trade_date: todayIst(),
    quantity: "1",
    price: "",
    amount: "",
    fees: "0",
    employee_amount: "",
    employer_amount: "",
    taxable_corpus: "",
    account_institution: "Manual",
  });

  useEffect(() => {
    if (!mForm.pan && pans[0]?.pan) {
      setMForm((prev) => ({ ...prev, pan: pans[0].pan }));
    }
  }, [pans, mForm.pan]);

  useEffect(() => {
    if (open) {
      setFormErr(null);
      setManualShortfall(null);
      setSearchResults([]);
      setCustomPanMode(pans.length === 0);
      if (prefill) {
        setSearchQuery(prefill.name);
        setMForm((prev) => ({
          ...prev,
          kind: prefill.kind,
          name: prefill.name,
          isin: prefill.isin,
          ticker: prefill.ticker,
          price: prefill.price,
          event_type:
            prefill.kind === "epf" || prefill.kind === "ppf" ? "CONTRIBUTION" : "BUY",
        }));
      } else {
        setSearchQuery("");
      }
      setTimeout(() => searchInputRef.current?.focus(), 50);
    }
  }, [open, prefill, pans.length]);

  // Editing any form field while a shortfall notice is open clears the notice, so confirming
  // always sends the values currently in the form.
  useEffect(() => {
    setManualShortfall(null);
  }, [mForm]);

  useEffect(() => {
    if (!open) return;
    const q = searchQuery.trim();
    if (!q || (prefill && q === prefill.name)) {
      setSearchResults([]);
      return;
    }
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`/api/instruments/search?q=${encodeURIComponent(q)}`);
        if (res.ok) {
          const rows = (await res.json()) as InstrumentSearchDto[];
          setSearchResults(rows);
          setDropdownOpen(true);
        }
      } catch {
        // ignore transient search errors
      }
    }, 180);
    return () => clearTimeout(timer);
  }, [open, searchQuery, prefill]);

  const computedAmount = useMemo(() => {
    const q = Number(mForm.quantity || "0");
    const p = Number(mForm.price || "0");
    if (Number.isFinite(q) && Number.isFinite(p) && q > 0 && p > 0) {
      return q * p;
    }
    return null;
  }, [mForm.quantity, mForm.price]);

  const buildManualPayload = () => {
    const q = Number(mForm.quantity || "1");
    const p = Number(mForm.price || "0");
    const amt =
      mForm.amount ||
      (Number.isFinite(q) && Number.isFinite(p) ? (q * p).toFixed(2) : "0.00");
    const payload: Record<string, string> = { ...mForm, amount: amt };
    if (!(mForm.kind === "epf" && mForm.event_type === "CONTRIBUTION")) {
      delete payload.employee_amount;
      delete payload.employer_amount;
    }
    if (!(mForm.kind === "epf" && mForm.event_type === "OPENING_LOT")) {
      delete payload.taxable_corpus;
    }
    return payload;
  };

  const sendManual = async (payload: Record<string, string | boolean>) => {
    setBusy(true);
    setFormErr(null);
    try {
      await onAddManualEvent(payload);
      setManualShortfall(null);
      setMForm((prev) => ({
        ...prev,
        name: "",
        ticker: "",
        isin: "",
        price: "",
        amount: "",
        employee_amount: "",
        employer_amount: "",
        taxable_corpus: "",
      }));
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.shortfalls.length > 0) {
        setManualShortfall({
          shortfalls: err.shortfalls,
          message: err.message,
        });
      } else {
        setFormErr(err instanceof Error ? err.message : "Failed to save event");
      }
    } finally {
      setBusy(false);
    }
  };

  const submitManual = async (e: React.FormEvent) => {
    e.preventDefault();
    setManualShortfall(null);
    await sendManual(buildManualPayload());
  };

  return (
    <RightPanel
      open={open}
      title="Add manual transaction or asset"
      subtitle="Appends an immutable ledger event"
      onClose={onClose}
    >
      <form onSubmit={submitManual} className="space-y-3 text-[13px]">
        <div className="relative">
          <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
            Search NSE / AMFI catalog
          </span>
          <div className="relative mt-1">
            <Search className="w-3.5 h-3.5 text-[var(--cv-ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              ref={searchInputRef}
              type="search"
              value={searchQuery}
              onFocus={() => searchResults.length > 0 && setDropdownOpen(true)}
              onChange={(e) => {
                setSearchQuery(e.target.value);
                setManualShortfall(null);
              }}
              placeholder="Type stock, MF, ISIN, or ticker…"
              className="w-full pl-8 pr-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface)] text-[13px]"
            />
          </div>
          {dropdownOpen && searchResults.length > 0 && (
            <div className="absolute z-40 mt-1 w-full max-h-56 overflow-y-auto rounded-[8px] border border-[var(--cv-rule-strong)] bg-[var(--cv-surface-raised)] shadow-[var(--cv-shadow-raised)] divide-y divide-[var(--cv-rule)]">
              {searchResults.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setMForm((prev) => ({
                      ...prev,
                      kind: item.kind,
                      name: item.name,
                      isin: item.isin || "",
                      ticker: item.ticker || "",
                      price: item.latest_price || prev.price,
                      event_type:
                        item.kind === "epf" || item.kind === "ppf"
                          ? "CONTRIBUTION"
                          : prev.event_type,
                    }));
                    setSearchQuery(item.name);
                    setDropdownOpen(false);
                  }}
                  className="w-full text-left px-3 py-2 hover:bg-[var(--cv-surface-sunken)] flex items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-[12px] truncate">{item.name}</div>
                    <div className="font-mono-code text-[11px] text-[var(--cv-ink-muted)]">
                      {item.kind.toUpperCase()} · {item.isin || item.ticker || "—"}
                    </div>
                  </div>
                  {item.latest_price && (
                    <span className="font-mono-code text-[11px] text-[var(--cv-accent)] shrink-0">
                      {privacy ? "₹ •••••" : `₹${Number(item.latest_price).toFixed(2)}`}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>

        <label className="block">
          <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">Owner PAN</span>
          {pans.length > 0 && !customPanMode ? (
            <select
              value={mForm.pan}
              onChange={(e) => {
                if (e.target.value === "__custom__") {
                  setCustomPanMode(true);
                  setMForm({ ...mForm, pan: "" });
                } else {
                  setMForm({ ...mForm, pan: e.target.value });
                }
              }}
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] text-[13px]"
            >
              {pans.map((p) => (
                <option key={p.pan} value={p.pan}>
                  {panOptionLabel(p)}
                </option>
              ))}
              <option value="__custom__">Enter another PAN…</option>
            </select>
          ) : (
            <div className="mt-1 flex items-center gap-2">
              <input
                required
                maxLength={10}
                value={mForm.pan}
                onChange={(e) => setMForm({ ...mForm, pan: e.target.value.toUpperCase() })}
                placeholder="ABCDE1234F"
                className="flex-1 px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code"
              />
              {pans.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setCustomPanMode(false);
                    setMForm({ ...mForm, pan: pans[0].pan });
                  }}
                  className="text-[11px] text-[var(--cv-accent)] hover:underline shrink-0"
                >
                  Use saved
                </button>
              )}
            </div>
          )}
        </label>

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">Asset kind</span>
            <select
              value={mForm.kind}
              onChange={(e) => {
                const nextKind = e.target.value;
                setMForm((prev) => ({
                  ...prev,
                  kind: nextKind,
                  event_type:
                    nextKind === "epf" || nextKind === "ppf"
                      ? "CONTRIBUTION"
                      : nextKind === "sgb"
                      ? "SGB_ISSUE"
                      : prev.event_type,
                }));
              }}
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            >
              <option value="equity">Indian Stock</option>
              <option value="etf">ETF</option>
              <option value="mutual_fund">Mutual Fund</option>
              <option value="sgb">SGB</option>
              <option value="epf">EPF</option>
              <option value="ppf">PPF</option>
              <option value="custom">Custom Asset</option>
            </select>
          </label>
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">Event type</span>
            <select
              value={mForm.event_type}
              onChange={(e) => setMForm({ ...mForm, event_type: e.target.value })}
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            >
              <option value="BUY">BUY</option>
              <option value="SELL">SELL</option>
              <option value="OPENING_LOT">OPENING_LOT</option>
              <option value="DIVIDEND">DIVIDEND</option>
              <option value="SGB_ISSUE">SGB_ISSUE</option>
              <option value="CONTRIBUTION">CONTRIBUTION</option>
              <option value="INTEREST">INTEREST</option>
              <option value="VALUATION">VALUATION</option>
            </select>
          </label>
        </div>

        <label className="block">
          <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
            Instrument name
          </span>
          <input
            required
            value={mForm.name}
            onChange={(e) => setMForm({ ...mForm, name: e.target.value })}
            placeholder="e.g. HDFC Bank Ltd or PPF"
            className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
          />
        </label>

        {mForm.kind !== "epf" && mForm.kind !== "ppf" && (
          <div className="grid grid-cols-2 gap-2">
            <label className="block">
              <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                ISIN (optional)
              </span>
              <input
                value={mForm.isin}
                onChange={(e) => setMForm({ ...mForm, isin: e.target.value.toUpperCase() })}
                placeholder="INE040A01034"
                className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code"
              />
            </label>
            <label className="block">
              <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                Ticker (optional)
              </span>
              <input
                value={mForm.ticker}
                onChange={(e) => setMForm({ ...mForm, ticker: e.target.value.toUpperCase() })}
                placeholder="HDFCBANK"
                className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)] font-mono-code"
              />
            </label>
          </div>
        )}

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
              Trade date
            </span>
            <input
              required
              type="date"
              value={mForm.trade_date}
              onChange={(e) => setMForm({ ...mForm, trade_date: e.target.value })}
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            />
          </label>
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">Quantity</span>
            <input
              required
              value={mForm.quantity}
              onChange={(e) => setMForm({ ...mForm, quantity: e.target.value })}
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            />
          </label>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
              Price / NAV
            </span>
            <input
              required
              value={mForm.price}
              onChange={(e) => setMForm({ ...mForm, price: e.target.value })}
              placeholder="1750.00"
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            />
          </label>
          <label className="block">
            <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
              Total amount (₹)
            </span>
            <input
              value={mForm.amount}
              onChange={(e) => setMForm({ ...mForm, amount: e.target.value })}
              placeholder="Auto qty × price"
              className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
            />
          </label>
        </div>

        {!mForm.amount && computedAmount !== null && (
          <div className="text-[11px] text-[var(--cv-ink-muted)]">
            Computed total:{" "}
            <span className="font-semibold font-mono-code text-[var(--cv-ink)]">
              {privacy
                ? "₹ •••••"
                : `₹${computedAmount.toLocaleString("en-IN", {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  })}`}
            </span>
          </div>
        )}

        {mForm.kind === "epf" && mForm.event_type === "CONTRIBUTION" && (
          <div className="space-y-1.5">
            <div className="grid grid-cols-2 gap-2">
              <label className="block">
                <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                  Employee amount (₹)
                </span>
                <input
                  value={mForm.employee_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employee_amount: e.target.value })
                  }
                  placeholder="Optional"
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
                />
              </label>
              <label className="block">
                <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                  Employer amount (₹)
                </span>
                <input
                  value={mForm.employer_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employer_amount: e.target.value })
                  }
                  placeholder="Optional"
                  className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
                />
              </label>
            </div>
            <p className="text-[11px] text-[var(--cv-ink-muted)] leading-snug">
              Employee + employer must add up to the total amount. If missing, the whole
              contribution counts as the employee&apos;s and the interest split is estimated.
            </p>
          </div>
        )}

        {mForm.kind === "epf" && mForm.event_type === "OPENING_LOT" && (
          <div className="space-y-1.5">
            <label className="block">
              <span className="text-[12px] font-semibold text-[var(--cv-ink-muted)]">
                Part of this balance in the taxable account (₹)
              </span>
              <input
                value={mForm.taxable_corpus}
                onChange={(e) =>
                  setMForm({ ...mForm, taxable_corpus: e.target.value })
                }
                placeholder="Optional; leave blank if unknown"
                className="mt-1 w-full px-2.5 py-1.5 rounded-[6px] border border-[var(--cv-rule)] bg-[var(--cv-surface)]"
              />
            </label>
            <p className="text-[11px] text-[var(--cv-ink-muted)] leading-snug">
              {beforeEpfTaxableStart(mForm.trade_date)
                ? "An opening balance before 1 April 2021 is all non-taxable."
                : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
            </p>
          </div>
        )}

        {manualShortfall && (
          <ShortfallNotice
            shortfalls={manualShortfall.shortfalls}
            message={manualShortfall.message}
            busy={busy}
            confirmLabel="Record anyway"
            onConfirm={() =>
              sendManual({ ...buildManualPayload(), confirm_shortfall: true })
            }
            onCancel={() => setManualShortfall(null)}
          />
        )}

        {formErr && (
          <div className="p-2 rounded-[6px] border border-[var(--cv-error)] bg-[var(--cv-error-soft)] text-[var(--cv-error)] text-[12px]">
            {formErr}
          </div>
        )}

        <button
          type="submit"
          disabled={busy}
          className="w-full py-2 px-3 rounded-[6px] bg-[var(--cv-accent)] hover:bg-[var(--cv-accent-hover)] text-[var(--cv-accent-ink)] font-semibold transition-colors"
        >
          {busy ? "Recording event…" : "Append ledger event"}
        </button>
      </form>
    </RightPanel>
  );
};
