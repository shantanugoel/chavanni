import React, { useEffect, useState } from "react";
import type { components } from "../../api/schema";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";

type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

export const SgbDetailsPanel: React.FC<{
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
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-rule last:border-b-0">
      <span className="text-xs text-ink-muted">{label}</span>
      <span className="font-mono text-xs text-right">{value}</span>
    </div>
  );
  return (
    <div className="p-2.5 rounded-md border border-rule bg-surface space-y-2 text-xs">
      <div className="flex items-center justify-between gap-2">
        <h4 className="font-medium text-sm">SGB details</h4>
        <Badge
          tone={details.from_builtin_table
              ? "neutral"
              : "warning"}
        >
          {details.from_builtin_table
            ? "From built-in table"
            : details.has_user_details
              ? "Entered by you"
              : "Details needed"}
        </Badge>
      </div>
      {details.series_name && (
        <div className="text-xs text-ink-muted">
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
          <p className="max-w-prose mt-1.5 text-xs text-ink-muted leading-snug">
            The issue price is the nominal price before the online discount, and is only the coupon
            base — it is never your purchase cost.
          </p>
          {details.source_issue && (
            <a
              href={details.source_issue}
              target="_blank"
              rel="noreferrer"
              className="mt-1 inline-block text-2xs text-accent underline break-all"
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
          <p className="max-w-prose text-xs text-ink-muted leading-snug">
            This ISIN is not in the built-in tranche table. Enter its details; they are used for
            clean pricing, and the nominal issue price is never your purchase cost.
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">Issue date</span>
              <Input
                type="date"
                value={issueDate}
                onChange={(e) => setIssueDate(e.target.value)}
                fieldSize="sm"
                className="w-full"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">Maturity date</span>
              <Input
                type="date"
                value={maturityDate}
                onChange={(e) => setMaturityDate(e.target.value)}
                fieldSize="sm"
                className="w-full"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">
                Nominal issue price / g (₹)
              </span>
              <Input
                type="text"
                inputMode="decimal"
                value={faceValue}
                onChange={(e) => setFaceValue(e.target.value)}
                fieldSize="sm"
                className="w-full"
              />
            </label>
            <label className="space-y-0.5">
              <span className="block text-2xs text-ink-muted">Coupon (% p.a., 0–20)</span>
              <Input
                type="text"
                inputMode="decimal"
                value={couponPct}
                onChange={(e) => setCouponPct(e.target.value)}
                fieldSize="sm"
                className="w-full"
              />
            </label>
          </div>
          {err && (
            <div
              role="alert"
              className="p-2 rounded-sm border border-error bg-error-soft text-error"
            >
              {err}
            </div>
          )}
          <Button
            type="submit"
            disabled={busy}
            variant="primary"
            size="sm"
          >
            {busy ? "Saving…" : "Save SGB details"}
          </Button>
        </form>
      )}
    </div>
  );
};
