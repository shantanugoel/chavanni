import React, { useState } from "react";
import type { components } from "../../api/schema";
import { rupeesInput, type EventEditPayload } from "../../lib/eventEdit";
import { makeSaveKey } from "../../lib/saveKey";
import { EMPLOYER_VALUE_HELP, EMPLOYER_VALUE_LABEL } from "../../lib/tax";
import { InfoTip } from "../common/InfoTip";
import { Money } from "../money/Money";
import { Badge, Button, Callout, Card, Field, Input } from "../ui";

type ForeignTaxDto = components["schemas"]["ForeignTaxDto"];
type ForeignGainDto = components["schemas"]["ForeignGainDto"];
type ForeignDividendDto = components["schemas"]["ForeignDividendDto"];
type OtherMethodDto = components["schemas"]["OtherMethodDto"];
type ExchangeRateUsedDto = components["schemas"]["ExchangeRateUsedDto"];
type RecentEventDto = components["schemas"]["RecentEventDto"];

const OTHER_METHOD = "Foreign-currency gain at the sale's rate";

/** Asks whether a person was resident and ordinarily resident in one tax year. */
export const ResidencyQuestion: React.FC<{
  residency: string;
  /** What each answer means for the figures around the question. */
  effect: { yes: string; no: string; unknown: string };
  fy: string;
  name: string;
  onAnswer: (answer: boolean | null) => Promise<void>;
}> = ({ residency, effect, fy, name, onAnswer }) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async (answer: boolean | null) => {
    setBusy(true);
    setErr(null);
    try {
      await onAnswer(answer);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not save the answer.");
    } finally {
      setBusy(false);
    }
  };
  const question = `Was ${name} resident and ordinarily resident in India in FY ${fy}?`;
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="text-sm min-w-0 flex-1 basis-72">
          <p className="font-medium">{question}</p>
          <p className="text-ink-muted">
            {residency === "yes" ? effect.yes : residency === "no" ? effect.no : effect.unknown}
          </p>
        </div>
        <div role="group" aria-label={question} className="flex flex-wrap items-center gap-2">
          {([["yes", true, "Yes"], ["no", false, "No"]] as const).map(([value, answer, label]) => (
            <Button
              key={value}
              size="sm"
              variant={residency === value ? "primary" : "secondary"}
              aria-pressed={residency === value}
              disabled={busy}
              onClick={() => void save(answer)}
            >
              {label}
            </Button>
          ))}
          {residency !== "unknown" && (
            <Button size="sm" variant="link" disabled={busy} onClick={() => void save(null)}>
              Clear answer
            </Button>
          )}
        </div>
      </div>
      {err && <Callout tone="error">{err}</Callout>}
    </>
  );
};

/** The disclaimer, the yearly residency question, and foreign gains by the other method. */
export const ForeignTaxPanel: React.FC<{
  status: ForeignTaxDto;
  otherMethod: OtherMethodDto | null;
  fy: string;
  name: string;
  privacy: boolean;
  onAnswer: (answer: boolean | null) => Promise<void>;
}> = ({ status, otherMethod, fy, name, privacy, onAnswer }) => (
  <Card as="section" className="p-4 space-y-3" aria-label="Foreign shares and dividends">
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="text-md font-semibold">Foreign shares and dividends</h2>
      <Badge tone="warning">Not verified</Badge>
    </div>
    <p className="text-sm leading-relaxed max-w-3xl">{status.disclaimer}</p>
    <ResidencyQuestion
      residency={status.residency}
      effect={{
        yes: "Foreign gains and dividends of this year are worked out.",
        no: "Nothing foreign is worked out for this year. Work it out by hand.",
        unknown:
          "Foreign gains and dividends are left out until you answer. Each tax year has its own answer.",
      }}
      fy={fy}
      name={name}
      onAnswer={onAnswer}
    />
    {otherMethod && (
      <div className="border-t border-rule pt-3 text-sm space-y-1" data-testid="other-method-totals">
        <div className="font-medium flex flex-wrap items-center gap-1.5">
          <span>{OTHER_METHOD}</span>
          <InfoTip
            label="The other common method"
            explanation="The whole gain in the foreign currency at the month-end rate before the sale. Shown to compare; never in the totals or the estimated tax."
          />
        </div>
        <div className="flex flex-wrap gap-x-6 gap-y-1">
          <span>
            Short term:{" "}
            <Money value={otherMethod.short_gain} privacy={privacy} decimals={2} signed />
          </span>
          <span>
            Long term:{" "}
            <Money value={otherMethod.long_gain} privacy={privacy} decimals={2} signed />
          </span>
        </div>
        {otherMethod.note && <p className="text-ink-muted">{otherMethod.note}</p>}
      </div>
    )}
  </Card>
);

const RateUsed: React.FC<{ rate: ExchangeRateUsedDto | null | undefined; currency: string }> = ({
  rate,
  currency,
}) => {
  if (!rate) return null;
  if (!rate.rate) return <>no {currency} rate for {rate.needed_for}</>;
  return (
    <>
      ₹{rate.rate} per {currency}, for {rate.needed_for}
      {rate.published_on && rate.published_on !== rate.needed_for
        ? ` (published ${rate.published_on})`
        : ""}
    </>
  );
};

/** The foreign-currency figures and rates behind one sale. */
export const ForeignGainDetails: React.FC<{ foreign: ForeignGainDto; privacy: boolean }> = ({
  foreign,
  privacy,
}) => {
  const native = (value: string | null | undefined) => (
    <Money value={value ?? null} privacy={privacy} decimals={2} currency={foreign.currency} />
  );
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm mb-3">
      <dt className="text-ink-muted">Cost</dt>
      <dd>
        {foreign.native_cost === null ? (
          <>
            Rupee value used for salary tax
            {foreign.purchase_rate && (
              <>
                , and {native(foreign.native_purchase_fees)} fees ·{" "}
                <RateUsed rate={foreign.purchase_rate} currency={foreign.currency} />
              </>
            )}
          </>
        ) : (
          <>
            {native(foreign.native_cost)} ·{" "}
            <RateUsed rate={foreign.purchase_rate} currency={foreign.currency} />
          </>
        )}
      </dd>
      <dt className="text-ink-muted">Sale</dt>
      <dd>
        {native(foreign.native_sale)} less {native(foreign.native_sale_fees)} fees ·{" "}
        <RateUsed rate={foreign.sale_rate} currency={foreign.currency} />
      </dd>
      <dt className="text-ink-muted">Other method</dt>
      <dd>
        {foreign.other_gain === null ? (
          foreign.other_note
        ) : (
          <>
            <Money value={foreign.other_gain} privacy={privacy} decimals={2} signed /> ·{" "}
            {foreign.other_term} · {OTHER_METHOD.toLowerCase()}
          </>
        )}
      </dd>
    </dl>
  );
};

/** Rupees and rates of one foreign dividend, and its foreign tax. */
export const ForeignDividendDetails: React.FC<{
  foreign: ForeignDividendDto;
  currency: string;
  privacy: boolean;
}> = ({ foreign, currency, privacy }) => (
  <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm mb-3">
    <dt className="text-ink-muted">Dividend rate</dt>
    <dd>
      <RateUsed rate={foreign.gross_rate} currency={currency} />
    </dd>
    {foreign.foreign_tax_rate && (
      <>
        <dt className="text-ink-muted">Foreign tax</dt>
        <dd>
          <Money value={foreign.foreign_tax} privacy={privacy} decimals={2} /> ·{" "}
          <RateUsed rate={foreign.foreign_tax_rate} currency={currency} />. No Foreign Tax Credit is
          worked out.
        </dd>
      </>
    )}
  </dl>
);

/** Enters the rupee value the employer taxed as salary, on the vest or ESPP purchase itself. */
export const EmployerValueForm: React.FC<{
  event: RecentEventDto;
  onSubmit: (eventId: number, payload: EventEditPayload) => Promise<void>;
  onCancel: () => void;
}> = ({ event, onSubmit, onCancel }) => {
  const [value, setValue] = useState(event.employer_tax_inr_per_share ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [saveKey] = useState(() => makeSaveKey());
  return (
    <form
      noValidate
      className="p-2.5 rounded-box border border-warning/60 bg-surface space-y-2 text-sm max-w-md"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!value.trim()) {
          setErr("Enter the rupee value per share.");
          return;
        }
        setBusy(true);
        setErr(null);
        try {
          await onSubmit(event.id, {
            employer_tax_inr_per_share: rupeesInput(value),
            save_key: saveKey,
          });
          onCancel();
        } catch (ex) {
          setErr(ex instanceof Error ? ex.message : "Could not save the value.");
          setBusy(false);
        }
      }}
    >
      <Field
        label={EMPLOYER_VALUE_LABEL}
        description={`${EMPLOYER_VALUE_HELP} For the shares received on ${event.trade_date}.`}
      >
        <Input
          autoFocus
          size="sm"
          inputMode="decimal"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </Field>
      {err && <Callout tone="error">{err}</Callout>}
      <div className="flex items-center gap-2">
        <Button type="submit" variant="primary" size="sm" disabled={busy}>
          {busy ? "Saving…" : "Save value"}
        </Button>
        <Button size="sm" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
};
