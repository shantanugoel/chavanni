import React from "react";
import type { components } from "../../api/schema";
import { beforeEpfTaxableStart } from "../../lib/eventEdit";
import {
  chosenAccountId,
  eventTypeForKind,
  eventTypesForKind,
  manualAccountChoices,
} from "../../lib/manualAccounts";
import { panOptionLabel } from "../../lib/pan";
import { Button } from "../ui/Button";
import { Input, Select } from "../ui/Field";

type PanDto = components["schemas"]["PanDto"];
type AccountDto = components["schemas"]["AccountDto"];

export interface ManualFormState {
  pan: string;
  kind: string;
  name: string;
  ticker: string;
  isin: string;
  event_type: string;
  trade_date: string;
  quantity: string;
  price: string;
  amount: string;
  fees: string;
  employee_amount: string;
  employer_amount: string;
  taxable_corpus: string;
  account_id: string;
  account_external_id: string;
}

export const ManualEventFields: React.FC<{
  pans: PanDto[];
  accounts?: AccountDto[];
  mForm: ManualFormState;
  setMForm: React.Dispatch<React.SetStateAction<ManualFormState>>;
  customPanMode: boolean;
  setCustomPanMode: React.Dispatch<React.SetStateAction<boolean>>;
  computedAmount: number | null;
  privacy: boolean;
}> = ({
  pans,
  accounts = [],
  mForm,
  setMForm,
  customPanMode,
  setCustomPanMode,
  computedAmount,
  privacy,
}) => {
  const choices = manualAccountChoices(accounts, mForm.pan, mForm.kind, mForm.isin);
  return (
  <>
        <label className="block">
          <span className="text-xs font-medium text-ink-muted">Owner PAN</span>
          {pans.length > 0 && !customPanMode ? (
            <Select
              value={mForm.pan}
              onChange={(e) => {
                if (e.target.value === "__custom__") {
                  setCustomPanMode(true);
                  setMForm({ ...mForm, pan: "" });
                } else {
                  setMForm({ ...mForm, pan: e.target.value });
                }
              }}
              fieldSize="md"
              className="mt-1 w-full"
            >
              {pans.map((p) => (
                <option key={p.pan} value={p.pan}>
                  {panOptionLabel(p)}
                </option>
              ))}
              <option value="__custom__">Enter another PAN…</option>
            </Select>
          ) : (
            <div className="mt-1 flex items-center gap-2">
              <Input
                required
                maxLength={10}
                value={mForm.pan}
                onChange={(e) => setMForm({ ...mForm, pan: e.target.value.toUpperCase() })}
                placeholder="ABCDE1234F"
                fieldSize="md"
                mono className="flex-1"
              />
              {pans.length > 0 && (
                <Button
                  onClick={() => {
                    setCustomPanMode(false);
                    setMForm({ ...mForm, pan: pans[0].pan });
                  }}
                  variant="link"
                  size="xs"
                  className="shrink-0"
                >
                  Use saved
                </Button>
              )}
            </div>
          )}
        </label>

        {choices.length > 0 && (
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">Account</span>
            <Select
              value={chosenAccountId(accounts, mForm)}
              onChange={(e) => setMForm({ ...mForm, account_id: e.target.value })}
              fieldSize="md"
              className="mt-1 w-full"
            >
              <option value="">Account by name, or a new one</option>
              {choices.map((a) => (
                <option key={a.id} value={String(a.id)}>
                  {a.institution} · {a.external_id}
                </option>
              ))}
            </Select>
          </label>
        )}

        {mForm.kind !== "nps" && !chosenAccountId(accounts, mForm) && (
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">
              Account name (optional)
            </span>
            <Input
              value={mForm.account_external_id}
              onChange={(e) => setMForm({ ...mForm, account_external_id: e.target.value })}
              placeholder="e.g. HOME-1; blank uses MANUAL-<last 4 of PAN>"
              fieldSize="md"
              className="mt-1 w-full"
            />
          </label>
        )}

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">Asset kind</span>
            <Select
              value={mForm.kind}
              onChange={(e) => {
                const nextKind = e.target.value;
                setMForm((prev) => ({
                  ...prev,
                  kind: nextKind,
                  event_type: eventTypeForKind(nextKind, prev.event_type),
                }));
              }}
              fieldSize="md"
              className="mt-1 w-full"
            >
              <option value="equity">Indian Stock</option>
              <option value="etf">ETF</option>
              <option value="mutual_fund">Mutual Fund</option>
              <option value="sgb">SGB</option>
              <option value="epf">EPF</option>
              <option value="ppf">PPF</option>
              <option value="custom">Custom Asset</option>
            </Select>
          </label>
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">Event type</span>
            <Select
              value={mForm.event_type}
              onChange={(e) => setMForm({ ...mForm, event_type: e.target.value })}
              fieldSize="md"
              className="mt-1 w-full"
            >
              {eventTypesForKind(mForm.kind).map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </Select>
          </label>
        </div>

        <label className="block">
          <span className="text-xs font-medium text-ink-muted">
            Instrument name
          </span>
          <Input
            required
            value={mForm.name}
            onChange={(e) => setMForm({ ...mForm, name: e.target.value })}
            placeholder="e.g. HDFC Bank Ltd or PPF"
            fieldSize="md"
            className="mt-1 w-full"
          />
        </label>

        {mForm.kind !== "epf" && mForm.kind !== "ppf" && (
          <div className="grid grid-cols-2 gap-2">
            <label className="block">
              <span className="text-xs font-medium text-ink-muted">
                ISIN (optional)
              </span>
              <Input
                value={mForm.isin}
                onChange={(e) => setMForm({ ...mForm, isin: e.target.value.toUpperCase() })}
                placeholder="INE040A01034"
                fieldSize="md"
                mono className="mt-1 w-full"
              />
            </label>
            <label className="block">
              <span className="text-xs font-medium text-ink-muted">
                Ticker (optional)
              </span>
              <Input
                value={mForm.ticker}
                onChange={(e) => setMForm({ ...mForm, ticker: e.target.value.toUpperCase() })}
                placeholder="HDFCBANK"
                fieldSize="md"
                mono className="mt-1 w-full"
              />
            </label>
          </div>
        )}

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">
              Trade date
            </span>
            <Input
              required
              type="date"
              value={mForm.trade_date}
              onChange={(e) => setMForm({ ...mForm, trade_date: e.target.value })}
              fieldSize="md"
              className="mt-1 w-full"
            />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">Quantity</span>
            <Input
              required
              value={mForm.quantity}
              onChange={(e) => setMForm({ ...mForm, quantity: e.target.value })}
              fieldSize="md"
              className="mt-1 w-full"
            />
          </label>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">
              Price / NAV
            </span>
            <Input
              required={!(mForm.kind === "custom" && mForm.event_type === "VALUATION")}
              value={mForm.price}
              onChange={(e) => setMForm({ ...mForm, price: e.target.value })}
              placeholder="1750.00"
              fieldSize="md"
              className="mt-1 w-full"
            />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-ink-muted">
              Total amount (₹)
            </span>
            <Input
              value={mForm.amount}
              onChange={(e) => setMForm({ ...mForm, amount: e.target.value })}
              placeholder={mForm.kind === "custom" ? "Enter amount" : "Auto qty × price"}
              fieldSize="md"
              className="mt-1 w-full"
            />
          </label>
        </div>

        {mForm.kind !== "custom" && !mForm.amount && computedAmount !== null && (
          <div className="text-2xs text-ink-muted">
            Computed total:{" "}
            <span className="font-medium font-mono text-ink">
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
                <span className="text-xs font-medium text-ink-muted">
                  Employee amount (₹)
                </span>
                <Input
                  value={mForm.employee_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employee_amount: e.target.value })
                  }
                  placeholder="Optional"
                  fieldSize="md"
                  className="mt-1 w-full"
                />
              </label>
              <label className="block">
                <span className="text-xs font-medium text-ink-muted">
                  Employer amount (₹)
                </span>
                <Input
                  value={mForm.employer_amount}
                  onChange={(e) =>
                    setMForm({ ...mForm, employer_amount: e.target.value })
                  }
                  placeholder="Optional"
                  fieldSize="md"
                  className="mt-1 w-full"
                />
              </label>
            </div>
            <p className="max-w-prose text-xs text-ink-muted leading-snug">
              Employee + employer must add up to the total amount. If missing, the whole
              contribution counts as the employee&apos;s and the interest split is estimated.
            </p>
          </div>
        )}

        {mForm.kind === "epf" && mForm.event_type === "OPENING_LOT" && (
          <div className="space-y-1.5">
            <label className="block">
              <span className="text-xs font-medium text-ink-muted">
                Part of this balance in the taxable account (₹)
              </span>
              <Input
                value={mForm.taxable_corpus}
                onChange={(e) =>
                  setMForm({ ...mForm, taxable_corpus: e.target.value })
                }
                placeholder="Optional; leave blank if unknown"
                fieldSize="md"
                className="mt-1 w-full"
              />
            </label>
            <p className="max-w-prose text-xs text-ink-muted leading-snug">
              {beforeEpfTaxableStart(mForm.trade_date)
                ? "An opening balance before 1 April 2021 is all non-taxable."
                : "Optional. The part of this opening balance already in the taxable account; leave blank if you don't know, and interest on it will be shown as unknown."}
            </p>
          </div>
        )}
  </>
  );
};
