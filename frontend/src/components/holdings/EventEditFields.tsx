import React from "react";
import { beforeEpfTaxableStart, type EventFormValues } from "../../lib/eventEdit";
import { eventTypeLabel } from "../../lib/labels";
import { editEventTypesForKind } from "../../lib/manualAccounts";
import { currencySymbol, manualFieldPlan } from "../../lib/manualEntry";
import { EMPLOYER_VALUE_HELP, EMPLOYER_VALUE_LABEL } from "../../lib/tax";
import { Field, Input, Select } from "../ui";

/** Shared transaction-edit form fields used by both the holding detail panel and the events table. */
export const EventEditFields: React.FC<{
  kind: string | null | undefined;
  currency?: string | null;
  draft: EventFormValues;
  setDraft: React.Dispatch<React.SetStateAction<EventFormValues>>;
  originalEventType: string;
  isStatementOpening: boolean;
  /** The saved vest has share counts, so their fields stay while both are being retyped. */
  savedVestShares: boolean;
  gridClassName: string;
  taxableCorpusFieldClassName?: string;
  rsuVestOptions?: Array<{ key: string; label: string }>;
}> = ({
  kind,
  currency = "INR",
  draft,
  setDraft,
  originalEventType,
  isStatementOpening,
  savedVestShares,
  gridClassName,
  taxableCorpusFieldClassName,
  rsuVestOptions = [],
}) => {
  const cleanCurrency = (currency || "INR").toUpperCase();
  const sym = currencySymbol(cleanCurrency);
  const plan = manualFieldPlan(kind ?? "", draft.event_type, cleanCurrency);
  return (
    <div className={gridClassName}>
      <Field label="Event type">
        <Select
          label="Event type"
          size="sm"
          value={draft.event_type}
          onValueChange={(v) => setDraft({ ...draft, event_type: v })}
          options={editEventTypesForKind(
            kind,
            originalEventType,
            isStatementOpening
          ).map((t) => ({ value: t, label: eventTypeLabel(t) }))}
        />
      </Field>
      <Field label={draft.event_type === "DIVIDEND" ? "Payment date" : "Trade date"}>
        <Input
          size="sm"
          type="date"
          required
          value={draft.trade_date}
          onChange={(e) => setDraft({ ...draft, trade_date: e.target.value })}
        />
      </Field>
      {plan.showQuantity && (
        <Field label="Units">
          <Input
            size="sm"
            type="text"
            required
            placeholder="Units"
            value={draft.quantity}
            onChange={(e) => setDraft({ ...draft, quantity: e.target.value })}
          />
        </Field>
      )}
      {plan.showPrice && (
        <Field label="Price">
          <Input
            size="sm"
            type="text"
            required
            placeholder="Price"
            value={draft.price}
            onChange={(e) => setDraft({ ...draft, price: e.target.value })}
          />
        </Field>
      )}
      <Field label={plan.mode === "units" ? "Amount" : plan.amountLabel}>
        <Input
          size="sm"
          type="text"
          required
          placeholder={plan.mode === "units" ? "Amount" : plan.amountPlaceholder}
          value={draft.amount}
          onChange={(e) => setDraft({ ...draft, amount: e.target.value })}
        />
      </Field>
      {plan.mode === "units" && (
        <Field label="Fees">
          <Input
            size="sm"
            type="text"
            required
            placeholder="Fees"
            value={draft.fees}
            onChange={(e) => setDraft({ ...draft, fees: e.target.value })}
          />
        </Field>
      )}
      {draft.event_type === "DIVIDEND" &&
        (cleanCurrency !== "INR" ||
          Boolean(
            draft.foreign_tax_withheld ||
              draft.dividend_tax_date ||
              draft.dividend_tax_country
          )) && (
          <>
            <Field label={`Tax withheld (${sym})`}>
              <Input
                size="sm"
                type="text"
                inputMode="decimal"
                placeholder="Optional"
                value={draft.foreign_tax_withheld}
                onChange={(e) =>
                  setDraft({ ...draft, foreign_tax_withheld: e.target.value })
                }
              />
            </Field>
            <Field label="Tax date">
              <Input
                size="sm"
                type="date"
                value={draft.dividend_tax_date}
                onChange={(e) =>
                  setDraft({ ...draft, dividend_tax_date: e.target.value })
                }
              />
            </Field>
            <Field label="Tax country">
              <Input
                size="sm"
                type="text"
                placeholder="e.g. US"
                value={draft.dividend_tax_country}
                onChange={(e) =>
                  setDraft({ ...draft, dividend_tax_country: e.target.value })
                }
              />
            </Field>
          </>
        )}
      {draft.event_type === "BUY" && cleanCurrency !== "INR" && (
        <Field label={EMPLOYER_VALUE_LABEL} description={EMPLOYER_VALUE_HELP}>
          <Input
            size="sm"
            type="text"
            inputMode="decimal"
            placeholder="Employee purchase (ESPP) only"
            value={draft.employer_tax_inr_per_share ?? ""}
            onChange={(e) =>
              setDraft({ ...draft, employer_tax_inr_per_share: e.target.value })
            }
          />
        </Field>
      )}
      {draft.event_type === "RSU_VEST" && (
        <>
          <Field label="Employer rupee value / share (₹)">
            <Input
              size="sm"
              type="text"
              inputMode="decimal"
              placeholder="Optional (for tax)"
              value={draft.employer_tax_inr_per_share ?? ""}
              onChange={(e) =>
                setDraft({ ...draft, employer_tax_inr_per_share: e.target.value })
              }
            />
          </Field>
          {(savedVestShares || draft.vested_shares || draft.withheld_shares) && (
            <>
              <Field label="Vested shares">
                <Input
                  size="sm"
                  type="text"
                  inputMode="decimal"
                  value={draft.vested_shares ?? ""}
                  onChange={(e) => setDraft({ ...draft, vested_shares: e.target.value })}
                />
              </Field>
              <Field label="Withheld shares">
                <Input
                  size="sm"
                  type="text"
                  inputMode="decimal"
                  value={draft.withheld_shares ?? ""}
                  onChange={(e) => setDraft({ ...draft, withheld_shares: e.target.value })}
                />
              </Field>
            </>
          )}
        </>
      )}
      {draft.event_type === "SELL" &&
        (rsuVestOptions.length > 0 || Boolean(draft.linked_vest_key)) && (
          <Field label="Linked RSU vest (cover sale)" className="col-span-2">
            <Select
              label="Linked RSU vest (cover sale)"
              size="sm"
              value={draft.linked_vest_key ?? ""}
              onValueChange={(v) => setDraft({ ...draft, linked_vest_key: v })}
              options={[
                { value: "", label: "None (use FIFO)" },
                ...rsuVestOptions.map((o) => ({ value: o.key, label: o.label })),
                ...(draft.linked_vest_key &&
                !rsuVestOptions.some((o) => o.key === draft.linked_vest_key)
                  ? [{ value: draft.linked_vest_key, label: "Linked RSU vest" }]
                  : []),
              ]}
            />
          </Field>
        )}
      {kind === "epf" && draft.event_type === "CONTRIBUTION" && (
        <>
          <Field label="Employee amount (₹)">
            <Input
              size="sm"
              type="text"
              inputMode="decimal"
              placeholder="Optional"
              value={draft.employee_amount}
              onChange={(e) => setDraft({ ...draft, employee_amount: e.target.value })}
            />
          </Field>
          <Field label="Employer amount (₹)">
            <Input
              size="sm"
              type="text"
              inputMode="decimal"
              placeholder="Optional"
              value={draft.employer_amount}
              onChange={(e) => setDraft({ ...draft, employer_amount: e.target.value })}
            />
          </Field>
          <p className="col-span-2 text-xs text-ink-muted">
            Employee + employer must add up to the total amount. Leave both empty if unknown; the
            interest split will be marked estimated.
          </p>
        </>
      )}
      {kind === "epf" && draft.event_type === "OPENING_LOT" && (
        <>
          <Field
            label="Part of this balance in the taxable account (₹)"
            className={taxableCorpusFieldClassName}
          >
            <Input
              size="sm"
              type="text"
              inputMode="decimal"
              placeholder="Optional; leave blank if unknown"
              value={draft.taxable_corpus}
              onChange={(e) => setDraft({ ...draft, taxable_corpus: e.target.value })}
            />
          </Field>
          <p className="col-span-2 text-xs text-ink-muted">
            {beforeEpfTaxableStart(draft.trade_date)
              ? "An opening balance before 1 April 2021 is all non-taxable."
              : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
          </p>
        </>
      )}
    </div>
  );
};
