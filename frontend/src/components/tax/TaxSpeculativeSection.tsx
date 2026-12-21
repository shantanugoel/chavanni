import React from "react";
import type { components } from "../../api/schema";
import { RuleDetails } from "./RuleDetails";
import { InfoTip } from "../common/InfoTip";
import { Money } from "../money/Money";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { ChevronDownIcon, ChevronRightIcon } from "../ui/icons";
import { ScrollArea } from "../ui/ScrollArea";

type GainsResponse = components["schemas"]["GainsResponse"];

export const TaxSpeculativeSection: React.FC<{
  gains: GainsResponse;
  privacy: boolean;
  rowsFiltered: boolean;
  expandedSpecKey: string | null;
  setExpandedSpecKey: React.Dispatch<React.SetStateAction<string | null>>;
}> = ({ gains, privacy, rowsFiltered, expandedSpecKey, setExpandedSpecKey }) => (
        <section className="space-y-2" aria-labelledby="speculative-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="speculative-heading" className="text-base font-medium flex flex-wrap items-center gap-2">
              <span>
                Speculative / intraday ({gains.speculative_rows.length}
                {gains.speculative_rows.length !== gains.speculative_rows_count
                  ? ` of ${gains.speculative_rows_count}`
                  : ""}
                )
              </span>
              <Badge tone="warning">
                Not verified
              </Badge>
              <InfoTip term="INTRADAY_SPECULATIVE" />
            </h3>
            <div className="text-xs text-ink-muted">
              {rowsFiltered ? "All-assets profit / loss total: " : "Profit / loss total: "}
              <Money value={gains.speculative_gain} privacy={privacy} decimals={2} signed showArrow />
            </div>
          </div>
          <p className="max-w-prose text-xs text-ink-muted leading-relaxed">
            Chavanni matches same-day buys and sells of the same share or ETF in the same account
            before FIFO. No Act, Rule or circular prescribes that matching, so this section is{" "}
            <strong>not verified</strong>. See{" "}
            <a
              href="https://github.com/shantanugoel/chavanni/blob/main/docs/tax-rules.md#intraday-speculative"
              target="_blank"
              rel="noreferrer"
              className="underline text-accent"
            >
              docs/tax-rules.md#intraday-speculative
            </a>
            . Speculation income is taxed at slab rates and is not included in the capital-gains
            estimate above; Chavanni doesn&apos;t know your slab. A speculation loss can be set off
            only against speculation profit, so it never reduces capital gains.
          </p>
          <ScrollArea label="Speculative sales" frame="card">
            <table className="cv-ledger-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Instrument</th>
                  <th>Account</th>
                  <th className="num">Units</th>
                  <th className="num">Buy value (₹)</th>
                  <th className="num">Buy fees (₹)</th>
                  <th className="num">Sale value (₹)</th>
                  <th className="num">Sale fees (₹)</th>
                  <th className="num">STT (₹)</th>
                  <th className="num">Gain (₹)</th>
                  <th>Rules</th>
                </tr>
              </thead>
              <tbody>
                {gains.speculative_rows.length === 0 ? (
                  <tr>
                    <td colSpan={11} className="text-center py-4 text-ink-muted">
                      No speculative matches in the selected asset filter.
                    </td>
                  </tr>
                ) : gains.speculative_rows.map((r) => {
                  const specKey = `${r.buy_event_id}-${r.sell_event_id}`;
                  const open = expandedSpecKey === specKey;
                  return (
                    <React.Fragment key={specKey}>
                      <tr>
                        <td className="font-mono text-xs whitespace-nowrap">{r.sell_date}</td>
                        <td className="font-medium">{r.instrument_name}</td>
                        <td className="text-xs">{r.account_label}</td>
                        <td className="num">{Number(r.units).toFixed(3)}</td>
                        <td className="num">
                          <Money value={r.buy_amount} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.buy_fees} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.sale_amount} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money value={r.sale_fees} privacy={privacy} decimals={2} />
                        </td>
                        <td className="num">
                          <Money
                            value={Number(r.buy_stt) + Number(r.sale_stt)}
                            privacy={privacy}
                            decimals={2}
                          />
                        </td>
                        <td className="num font-medium">
                          <Money value={r.gain} privacy={privacy} decimals={2} signed showArrow />
                        </td>
                        <td className="text-xs whitespace-nowrap">
                          <Button
                            aria-expanded={open}
                            aria-controls={`spec-details-${specKey}`}
                            aria-label={`${open ? "Hide" : "Show"} tax rules, cost source and assumptions for ${r.instrument_name} on ${r.sell_date}`}
                            onClick={() => setExpandedSpecKey(open ? null : specKey)}
                            variant="secondary"
                            size="xs"
                          >
                            {open ? <ChevronDownIcon className="w-3 h-3" aria-hidden /> : <ChevronRightIcon className="w-3 h-3" aria-hidden />}
                            Rules
                          </Button>
                        </td>
                      </tr>
                      {open && (
                        <tr className="cv-expanded-row">
                          <td colSpan={11}>
                            <div id={`spec-details-${specKey}`} className="cv-expanded-cell">
                              <RuleDetails
                                rules={r.rules}
                                assumptions={r.assumptions}
                                costSource={r.cost_source}
                                privacy={privacy}
                              />
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
              {gains.speculative_rows.length > 0 && (
                <tfoot>
                  <tr>
                    <td>Total ({gains.speculative_rows.length})</td>
                    <td />
                    <td />
                    <td className="num">—</td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.buy_amount), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.buy_fees), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.sale_amount), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.sale_fees), 0)}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce(
                          (s, r) => s + Number(r.buy_stt) + Number(r.sale_stt),
                          0
                        )}
                        privacy={privacy}
                        decimals={2}
                      />
                    </td>
                    <td className="num">
                      <Money
                        value={gains.speculative_rows.reduce((s, r) => s + Number(r.gain), 0)}
                        privacy={privacy}
                        decimals={2}
                        signed
                        showArrow
                      />
                    </td>
                    <td />
                  </tr>
                </tfoot>
              )}
            </table>
          </ScrollArea>
          <p className="max-w-prose text-xs text-ink-muted">
            Gain (₹) is before STT; STT is shown separately and is never deducted from this gain
            (same convention as capital-gains rows).
          </p>
        </section>
  );
