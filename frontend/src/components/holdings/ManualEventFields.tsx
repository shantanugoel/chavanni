import React from "react";
import type { components } from "../../api/schema";
import { beforeEpfTaxableStart } from "../../lib/eventEdit";
import {
  chosenAccountId,
  eventTypesForKind,
  manualAccountChoices,
} from "../../lib/manualAccounts";
import {
  canRepeatMonthly,
  currencySymbol,
  INR_ONLY_KINDS,
  instrumentNamePlaceholder,
  manualFieldPlan,
  showsInstrumentIdentifiers,
} from "../../lib/manualEntry";
import { panOptionLabel } from "../../lib/pan";
import { EMPLOYER_VALUE_HELP, EMPLOYER_VALUE_LABEL } from "../../lib/tax";
import { monthOf } from "../../lib/monthly";
import { formatDayMonth, todayIst } from "../../lib/istDate";
import { X } from "../ui/icons";
import { Button, Field, Input, NativeSelect } from "../ui";
import { eventTypeLabel } from "../../lib/labels";

type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];

export interface ManualFormState {
  pan: string;
  kind: string;
  currency: string;
  name: string;
  ticker: string;
  isin: string;
  event_type: string;
  trade_date: string;
  quantity: string;
  price: string;
  amount: string;
  fees: string;
  foreign_tax_withheld: string;
  dividend_tax_date: string;
  dividend_tax_country: string;
  rsu_tax_mode: "none" | "withheld" | "sell_to_cover";
  withheld_shares: string;
  employer_tax_inr_per_share: string;
  cover_sale_date: string;
  cover_sale_shares: string;
  cover_sale_price: string;
  cover_sale_fees: string;
  employee_amount: string;
  employer_amount: string;
  taxable_corpus: string;
  account_id: string;
  account_external_id: string;
  fd_reference: string;
  fd_rate_pct: string;
  fd_maturity_date: string;
  /** Add the entry again each month up to this date; blank adds it once. */
  repeat_until: string;
  /** The months to leave out. */
  skipped_months: string[];
}

const sectionLegend =
  "text-xs font-semibold uppercase tracking-wide text-ink-muted mb-1";

export const ManualEventFields: React.FC<{
  pans: PanDto[];
  accounts?: AccountDto[];
  mForm: ManualFormState;
  setMForm: React.Dispatch<React.SetStateAction<ManualFormState>>;
  lockedDeposit?: boolean;
  lockedCurrency?: boolean;
  customPanMode: boolean;
  setCustomPanMode: React.Dispatch<React.SetStateAction<boolean>>;
  computedAmount: number | null;
  privacy: boolean;
  searchSlot?: React.ReactNode;
  onKindChange: (nextKind: string) => void;
  kindInputRef?: React.RefObject<HTMLSelectElement | null>;
  dateInputRef?: React.RefObject<HTMLInputElement | null>;
  /** The further dates this entry is added on. */
  repeatDates: string[];
  /** Those of the chosen dates that already have an entry like this one. */
  takenDates: string[];
}> = ({
  pans,
  accounts = [],
  mForm,
  setMForm,
  lockedDeposit = false,
  lockedCurrency = false,
  customPanMode,
  setCustomPanMode,
  computedAmount,
  privacy,
  searchSlot,
  onKindChange,
  kindInputRef,
  dateInputRef,
  repeatDates,
  takenDates,
}) => {
  const choices = manualAccountChoices(accounts, mForm.pan, mForm.kind, mForm.isin);
  const currency = (mForm.currency || "INR").toUpperCase();
  const sym = currencySymbol(currency);
  const isInr = currency === "INR";
  const plan = manualFieldPlan(mForm.kind, mForm.event_type, currency);

  const isRsuVest = mForm.event_type === "RSU_VEST";

  const tradeDate = (
    <Field
      label={
        repeatDates.length > 0
          ? "First date"
          : mForm.event_type === "DIVIDEND"
          ? "Payment date"
          : isRsuVest
          ? "Allotment / vest date"
          : "Trade date"
      }
    >
      <Input
        required
        ref={dateInputRef}
        type="date"
        value={mForm.trade_date}
        onChange={(e) => setMForm({ ...mForm, trade_date: e.target.value })}
      />
    </Field>
  );

  const handleEventTypeChange = (nextEvent: string) => {
    setMForm((prev) => ({
      ...prev,
      event_type: nextEvent,
      amount: "",
      foreign_tax_withheld: nextEvent === "DIVIDEND" ? prev.foreign_tax_withheld : "",
      dividend_tax_date: nextEvent === "DIVIDEND" ? prev.dividend_tax_date : "",
      dividend_tax_country: nextEvent === "DIVIDEND" ? prev.dividend_tax_country : "",
      rsu_tax_mode: nextEvent === "RSU_VEST" ? prev.rsu_tax_mode : "none",
      withheld_shares: nextEvent === "RSU_VEST" ? prev.withheld_shares : "",
      employer_tax_inr_per_share:
        nextEvent === "RSU_VEST" || nextEvent === "BUY" ? prev.employer_tax_inr_per_share : "",
      cover_sale_date: nextEvent === "RSU_VEST" ? prev.cover_sale_date : "",
      cover_sale_shares: nextEvent === "RSU_VEST" ? prev.cover_sale_shares : "",
      cover_sale_price: nextEvent === "RSU_VEST" ? prev.cover_sale_price : "",
      cover_sale_fees: nextEvent === "RSU_VEST" ? prev.cover_sale_fees : "0",
      employee_amount:
        prev.kind === "epf" && nextEvent === "CONTRIBUTION" ? prev.employee_amount : "",
      employer_amount:
        prev.kind === "epf" && nextEvent === "CONTRIBUTION" ? prev.employer_amount : "",
      taxable_corpus:
        prev.kind === "epf" && nextEvent === "OPENING_LOT" ? prev.taxable_corpus : "",
    }));
  };

  const currencyDisabled = lockedDeposit || lockedCurrency || INR_ONLY_KINDS.has(mForm.kind);

  return (
    <>
      <fieldset className="min-w-0 space-y-2 border-0 p-0">
        <legend className={sectionLegend}>What are you adding?</legend>
        <div className="grid grid-cols-3 gap-2">
          <Field label="Asset kind">
            <NativeSelect
              disabled={lockedDeposit}
              ref={kindInputRef}
              value={mForm.kind}
              onChange={(e) => onKindChange(e.target.value)}
            >
              <option value="equity">Stock</option>
              <option value="etf">ETF</option>
              <option value="mutual_fund">Mutual Fund</option>
              <option value="sgb">SGB</option>
              <option value="epf">EPF</option>
              <option value="ppf">PPF</option>
              <option value="fixed_deposit">Fixed Deposit</option>
              <option value="custom">Custom Asset</option>
            </NativeSelect>
          </Field>
          <Field label="Event type">
            <NativeSelect
              value={mForm.event_type}
              onChange={(e) => handleEventTypeChange(e.target.value)}
            >
              {eventTypesForKind(mForm.kind).map((t) => (
                <option key={t} value={t}>
                  {eventTypeLabel(t)}
                </option>
              ))}
            </NativeSelect>
          </Field>
          <Field label="Currency">
            <NativeSelect
              disabled={currencyDisabled}
              value={currency}
              onChange={(e) =>
                setMForm((prev) => ({
                  ...prev,
                  currency: e.target.value,
                  price: "",
                  amount: "",
                }))
              }
            >
              <option value="INR">INR (₹)</option>
              <option value="USD">USD ($)</option>
            </NativeSelect>
          </Field>
        </div>
      </fieldset>

      <fieldset className="min-w-0 space-y-2 border-0 p-0">
        <legend className={sectionLegend}>Instrument</legend>
        {searchSlot}
        <Field label="Instrument name">
          <Input
            required
            readOnly={lockedDeposit}
            value={mForm.name}
            onChange={(e) => setMForm({ ...mForm, name: e.target.value })}
            placeholder={instrumentNamePlaceholder(mForm.kind)}
          />
        </Field>

        {mForm.kind === "fixed_deposit" && !lockedDeposit && (
          <>
            <Field label="FD account or receipt reference (optional)">
              <Input
                autoComplete="off"
                spellCheck={false}
                maxLength={128}
                value={mForm.fd_reference}
                onChange={(e) => setMForm({ ...mForm, fd_reference: e.target.value })}
              />
            </Field>
            <div className="grid grid-cols-2 gap-2">
              <Field label="Annual rate % (optional)">
                <Input
                  inputMode="decimal"
                  maxLength={16}
                  placeholder="7.25"
                  value={mForm.fd_rate_pct}
                  onChange={(e) => setMForm({ ...mForm, fd_rate_pct: e.target.value })}
                />
              </Field>
              <Field label="Maturity (optional)">
                <Input
                  type="date"
                  value={mForm.fd_maturity_date}
                  onChange={(e) => setMForm({ ...mForm, fd_maturity_date: e.target.value })}
                />
              </Field>
            </div>
          </>
        )}

        {showsInstrumentIdentifiers(mForm.kind) && (
          <div className="grid grid-cols-2 gap-2">
            <Field label="ISIN (optional)">
              <Input
                value={mForm.isin}
                onChange={(e) => {
                  const isin = e.target.value.toUpperCase();
                  setMForm((prev) => {
                    const next = { ...prev, isin };
                    if (!chosenAccountId(accounts, next)) next.account_id = "";
                    return next;
                  });
                }}
                placeholder="INE040A01034"
                mono
              />
            </Field>
            <Field label="Ticker (optional)">
              <Input
                value={mForm.ticker}
                onChange={(e) =>
                  setMForm({ ...mForm, ticker: e.target.value.toUpperCase() })
                }
                placeholder="HDFCBANK"
                mono
              />
            </Field>
          </div>
        )}
      </fieldset>

      <fieldset className="min-w-0 space-y-2 border-0 p-0">
        <legend className={sectionLegend}>Owner &amp; account</legend>
        <Field label="Owner PAN">
          {pans.length > 0 && !customPanMode ? (
            <NativeSelect
              disabled={lockedDeposit}
              value={mForm.pan}
              onChange={(e) => {
                if (e.target.value === "__custom__") {
                  setCustomPanMode(true);
                  setMForm({ ...mForm, pan: "" });
                } else {
                  setMForm({ ...mForm, pan: e.target.value });
                }
              }}
            >
              {pans.map((p) => (
                <option key={p.pan} value={p.pan}>
                  {panOptionLabel(p)}
                </option>
              ))}
              <option value="__custom__">Enter another PAN…</option>
            </NativeSelect>
          ) : (
            <div className="flex items-center gap-2">
              <Input
                required
                maxLength={10}
                value={mForm.pan}
                onChange={(e) => setMForm({ ...mForm, pan: e.target.value.toUpperCase() })}
                placeholder="ABCDE1234F"
                mono
                className="flex-1"
              />
              {pans.length > 0 && (
                <Button
                  variant="link"
                  size="sm"
                  onClick={() => {
                    setCustomPanMode(false);
                    setMForm({ ...mForm, pan: pans[0].pan });
                  }}
                >
                  Use saved
                </Button>
              )}
            </div>
          )}
        </Field>

        {choices.length > 0 && (
          <Field label="Account">
            <NativeSelect
              disabled={lockedDeposit}
              value={chosenAccountId(accounts, mForm)}
              onChange={(e) => setMForm({ ...mForm, account_id: e.target.value })}
            >
              <option value="">Account by name, or a new one</option>
              {choices.map((a) => (
                <option key={a.id} value={String(a.id)}>
                  {a.institution} · {a.external_id}
                </option>
              ))}
            </NativeSelect>
          </Field>
        )}

        {mForm.kind !== "nps" && !chosenAccountId(accounts, mForm) && (
          <Field label="Account name (optional)">
            <Input
              value={mForm.account_external_id}
              onChange={(e) => setMForm({ ...mForm, account_external_id: e.target.value })}
              placeholder="e.g. HOME-1; blank uses MANUAL-<last 4 of PAN>"
            />
          </Field>
        )}
      </fieldset>

      <fieldset className="min-w-0 space-y-2 border-0 p-0">
        <legend className={sectionLegend}>Transaction details</legend>

        {plan.mode === "units" && !isRsuVest && (
          <>
            <div className="grid grid-cols-2 gap-2">
              {tradeDate}
              <Field label={plan.quantityLabel}>
                <Input
                  required
                  value={mForm.quantity}
                  onChange={(e) => setMForm({ ...mForm, quantity: e.target.value })}
                />
              </Field>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <Field label="Price / NAV">
                <Input
                  required
                  value={mForm.price}
                  onChange={(e) => setMForm({ ...mForm, price: e.target.value })}
                  placeholder="1750.00"
                />
              </Field>
              <Field label={plan.amountLabel}>
                <Input
                  required={plan.amountRequired}
                  value={mForm.amount}
                  onChange={(e) => setMForm({ ...mForm, amount: e.target.value })}
                  placeholder={plan.amountPlaceholder}
                />
              </Field>
            </div>
          </>
        )}

        {plan.mode === "units" && mForm.event_type === "BUY" && !isInr && (
          <Field label={EMPLOYER_VALUE_LABEL} optional description={`Only for shares bought through your employer (ESPP). ${EMPLOYER_VALUE_HELP}`}>
            <Input
              inputMode="decimal"
              value={mForm.employer_tax_inr_per_share}
              onChange={(e) => setMForm({ ...mForm, employer_tax_inr_per_share: e.target.value })}
            />
          </Field>
        )}

        {isRsuVest && (
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              {tradeDate}
              <Field label="Shares vested">
                <Input
                  required
                  inputMode="decimal"
                  value={mForm.quantity}
                  onChange={(e) => setMForm({ ...mForm, quantity: e.target.value })}
                  placeholder="40"
                />
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Field label={`Market value per share (${sym})`}>
                <Input
                  required
                  inputMode="decimal"
                  value={mForm.price}
                  onChange={(e) => setMForm({ ...mForm, price: e.target.value })}
                  placeholder={isInr ? "1000.00" : "150.00"}
                />
              </Field>
              <Field label="Employer rupee value / share (₹)" optional>
                <Input
                  inputMode="decimal"
                  value={mForm.employer_tax_inr_per_share}
                  onChange={(e) =>
                    setMForm({ ...mForm, employer_tax_inr_per_share: e.target.value })
                  }
                  placeholder="For tax only"
                />
              </Field>
            </div>
            <Field label="Tax at vest">
              <NativeSelect
                value={mForm.rsu_tax_mode}
                onChange={(e) => {
                  const mode = e.target.value as ManualFormState["rsu_tax_mode"];
                  setMForm((prev) => ({
                    ...prev,
                    rsu_tax_mode: mode,
                    withheld_shares: mode === "withheld" ? prev.withheld_shares : "",
                    cover_sale_date:
                      mode === "sell_to_cover"
                        ? prev.cover_sale_date || prev.trade_date
                        : "",
                    cover_sale_shares: mode === "sell_to_cover" ? prev.cover_sale_shares : "",
                    cover_sale_price:
                      mode === "sell_to_cover"
                        ? prev.cover_sale_price || prev.price
                        : "",
                    cover_sale_fees: mode === "sell_to_cover" ? prev.cover_sale_fees : "0",
                  }));
                }}
              >
                <option value="none">No shares withheld or sold</option>
                <option value="withheld">Shares withheld for tax (never issued)</option>
                <option value="sell_to_cover">Shares sold to cover tax</option>
              </NativeSelect>
            </Field>
            {mForm.rsu_tax_mode === "withheld" && (
              <div className="space-y-1.5 rounded-box border border-rule bg-surface-sunken/40 p-2.5">
                <Field label="Shares withheld for tax">
                  <Input
                    required
                    inputMode="decimal"
                    value={mForm.withheld_shares}
                    onChange={(e) => setMForm({ ...mForm, withheld_shares: e.target.value })}
                    placeholder="14"
                  />
                </Field>
                <p className="text-xs text-ink-muted leading-snug">
                  Withheld shares are never issued and are not a sale. Only the shares received
                  are recorded, with cost based on those shares. Tax withheld on a vest is salary
                  tax, never foreign dividend tax credit.
                </p>
              </div>
            )}
            {mForm.rsu_tax_mode === "sell_to_cover" && (
              <div className="space-y-1.5 rounded-box border border-rule bg-surface-sunken/40 p-2.5">
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Cover sale date">
                    <Input
                      required
                      type="date"
                      min={mForm.trade_date}
                      value={mForm.cover_sale_date || mForm.trade_date}
                      onChange={(e) =>
                        setMForm({ ...mForm, cover_sale_date: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="Shares sold to cover">
                    <Input
                      required
                      inputMode="decimal"
                      value={mForm.cover_sale_shares}
                      onChange={(e) =>
                        setMForm({ ...mForm, cover_sale_shares: e.target.value })
                      }
                      placeholder="14"
                    />
                  </Field>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Field label={`Cover sale price (${sym})`}>
                    <Input
                      required
                      inputMode="decimal"
                      value={mForm.cover_sale_price}
                      onChange={(e) =>
                        setMForm({ ...mForm, cover_sale_price: e.target.value })
                      }
                      placeholder={mForm.price || "150.00"}
                    />
                  </Field>
                  <Field label={`Cover sale fees (${sym})`}>
                    <Input
                      inputMode="decimal"
                      value={mForm.cover_sale_fees}
                      onChange={(e) =>
                        setMForm({ ...mForm, cover_sale_fees: e.target.value })
                      }
                      placeholder="0"
                    />
                  </Field>
                </div>
                <p className="text-xs text-ink-muted leading-snug">
                  Records the full vest and links this cover sale to its lot, leaving older lots
                  untouched.
                </p>
              </div>
            )}
          </div>
        )}

        {plan.mode === "custom_valuation" && (
          <>
            <div className="grid grid-cols-2 gap-2">
              {tradeDate}
              <Field label={plan.quantityLabel}>
                <Input
                  required
                  value={mForm.quantity}
                  onChange={(e) => setMForm({ ...mForm, quantity: e.target.value })}
                />
              </Field>
            </div>
            <Field label={plan.amountLabel}>
              <Input
                required={plan.amountRequired}
                value={mForm.amount}
                onChange={(e) => setMForm({ ...mForm, amount: e.target.value })}
                placeholder={plan.amountPlaceholder}
              />
            </Field>
          </>
        )}

        {plan.mode === "amount" && (
          <div className="grid grid-cols-2 gap-2">
            {tradeDate}
            <Field label={plan.amountLabel}>
              <Input
                required={plan.amountRequired}
                value={mForm.amount}
                onChange={(e) => setMForm({ ...mForm, amount: e.target.value })}
                placeholder={plan.amountPlaceholder}
              />
            </Field>
          </div>
        )}

        {canRepeatMonthly(mForm.kind, mForm.event_type) && (
          <>
            <Field label="Repeat every month until" optional>
              <Input
                type="date"
                min={mForm.trade_date}
                max={todayIst()}
                value={mForm.repeat_until}
                onChange={(e) =>
                  setMForm({ ...mForm, repeat_until: e.target.value })
                }
              />
            </Field>
            {takenDates.some((day) => day !== mForm.trade_date) && (
              <p role="status" className="text-xs text-ink-muted">
                Left out because they are already entered:{" "}
                {takenDates.filter((day) => day !== mForm.trade_date).map((day) => formatDayMonth(day)).join(", ")}.
              </p>
            )}
            {mForm.repeat_until && mForm.skipped_months.length > 0 && (
              <Button
                variant="link"
                size="sm"
                onClick={() => setMForm({ ...mForm, skipped_months: [] })}
              >
                Put back the {mForm.skipped_months.length} you left out
              </Button>
            )}
            {repeatDates.length > 0 && (
              <div className="space-y-1.5">
                <p className="text-xs text-ink-muted">
                  Also added on these dates. Press one to leave it out.
                </p>
                <div className="flex max-h-40 flex-wrap gap-1.5 overflow-y-auto">
                  {repeatDates.map((day) => (
                    <Button
                      key={day}
                      size="sm"
                      iconEnd={<X />}
                      aria-label={`Leave out ${formatDayMonth(day)}`}
                      onClick={() =>
                        setMForm({ ...mForm, skipped_months: [...mForm.skipped_months, monthOf(day)] })
                      }
                    >
                      {formatDayMonth(day)}
                    </Button>
                  ))}
                </div>
              </div>
            )}
          </>
        )}

        {takenDates.includes(mForm.trade_date) && (
          <p role="status" className="text-xs text-warning">
            This account already has an entry of this type on {formatDayMonth(mForm.trade_date)}.
            Saving adds another.
          </p>
        )}

        {plan.showComputedTotal && !isRsuVest && !mForm.amount && computedAmount !== null && (
          <div className="text-xs text-ink-muted">
            Computed total:{" "}
            <span className="font-semibold font-mono-figure text-ink">
              {privacy
                ? `${sym} •••••`
                : `${sym}${computedAmount.toLocaleString(isInr ? "en-IN" : "en-US", {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  })}`}
            </span>
          </div>
        )}

        {mForm.event_type === "DIVIDEND" &&
          (!isInr ||
            Boolean(
              mForm.foreign_tax_withheld ||
                mForm.dividend_tax_date ||
                mForm.dividend_tax_country
            )) && (
            <div className="space-y-1.5 rounded-box border border-rule bg-surface-sunken/40 p-2.5">
              <div className="text-xs font-semibold text-ink-muted">
                Foreign dividend tax withheld (optional)
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <Field label={`Tax withheld (${sym})`}>
                  <Input
                    value={mForm.foreign_tax_withheld}
                    onChange={(e) =>
                      setMForm({ ...mForm, foreign_tax_withheld: e.target.value })
                    }
                    placeholder="0.00"
                  />
                </Field>
                <Field label="Tax date">
                  <Input
                    type="date"
                    value={mForm.dividend_tax_date}
                    onChange={(e) =>
                      setMForm({ ...mForm, dividend_tax_date: e.target.value })
                    }
                  />
                </Field>
                <Field label="Tax country">
                  <Input
                    value={mForm.dividend_tax_country}
                    onChange={(e) =>
                      setMForm({ ...mForm, dividend_tax_country: e.target.value })
                    }
                    placeholder="e.g. US"
                  />
                </Field>
              </div>
              {Number(mForm.amount || "0") > 0 &&
                Number(mForm.foreign_tax_withheld || "0") > 0 &&
                Number(mForm.foreign_tax_withheld) <= Number(mForm.amount) && (
                  <p className="text-xs text-ink-muted">
                    Cash received for returns:{" "}
                    <span className="font-mono-figure font-semibold text-ink">
                      {privacy
                        ? `${sym} •••••`
                        : `${sym}${(
                            Number(mForm.amount) - Number(mForm.foreign_tax_withheld)
                          ).toLocaleString(isInr ? "en-IN" : "en-US", {
                            minimumFractionDigits: 2,
                            maximumFractionDigits: 2,
                          })}`}
                    </span>
                  </p>
                )}
            </div>
          )}

        {mForm.kind === "epf" && mForm.event_type === "CONTRIBUTION" && (
          <div className="space-y-1.5">
            <div className="grid grid-cols-2 gap-2">
              <Field label="Employee amount (₹)">
                <Input
                  value={mForm.employee_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employee_amount: e.target.value })
                  }
                  placeholder="Optional"
                />
              </Field>
              <Field label="Employer amount (₹)">
                <Input
                  value={mForm.employer_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employer_amount: e.target.value })
                  }
                  placeholder="Optional"
                />
              </Field>
            </div>
            <p className="text-xs text-ink-muted leading-snug">
              Employee + employer must add up to the total amount. If missing, the whole
              contribution counts as the employee&apos;s and the interest split is estimated.
            </p>
          </div>
        )}

        {mForm.kind === "epf" && mForm.event_type === "OPENING_LOT" && (
          <div className="space-y-1.5">
            <Field label="Part of this balance in the taxable account (₹)">
              <Input
                value={mForm.taxable_corpus}
                onChange={(e) =>
                  setMForm({ ...mForm, taxable_corpus: e.target.value })
                }
                placeholder="Optional; leave blank if unknown"
              />
            </Field>
            <p className="text-xs text-ink-muted leading-snug">
              {beforeEpfTaxableStart(mForm.trade_date)
                ? "An opening balance before 1 April 2021 is all non-taxable."
                : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
            </p>
          </div>
        )}
      </fieldset>
    </>
  );
};
