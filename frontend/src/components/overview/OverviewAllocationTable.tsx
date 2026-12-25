import React from "react";
import type { components } from "../../api/schema";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { bucketGlyph } from "../common/marks/kinds";
import { Mark } from "../common/marks/Mark";
import { Card } from "../ui";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewAllocationTable: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
}> = ({ data, privacy }) => {
  return (
          <section className="space-y-2">
            <h2 className="text-lg font-semibold tracking-tight">Asset allocation summary</h2>
            <Card className="overflow-x-auto" tabIndex={0}>
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Bucket</th>
                    <th className="num hidden md:table-cell">Invested</th>
                    <th className="num">Current value</th>
                    <th className="num hidden md:table-cell">Weight</th>
                    <th className="num hidden md:table-cell">Unrealized gain</th>
                  </tr>
                </thead>
                <tbody>
                  {data.allocation_rows.map((row) => (
                    <tr key={row.label} className="mk-play">
                      <td className="font-semibold">
                        <span className="inline-flex items-center gap-2">
                          <Mark name={bucketGlyph(row.label)} className="text-xl" />
                          <span>{row.label}</span>
                        </span>
                        <div className="pl-8.5 text-xs font-normal text-ink-muted md:hidden">
                          {row.pct !== null ? `${row.pct}% ` : ""}
                          <QualityBadge
                            quality={row.quality}
                            subject={`${row.label} allocation`}
                            compact
                          />
                        </div>
                      </td>
                      <td className="num hidden md:table-cell">
                        <span className="inline-flex items-center justify-end gap-1 flex-wrap">
                          <Money value={row.cost_basis} privacy={privacy} short />
                          <QualityBadge
                            quality={row.quality}
                            subject={`${row.label} allocation`}
                            compact
                          />
                        </span>
                      </td>
                      <td className="num font-semibold">
                        <Money value={row.market_value} privacy={privacy} short />
                        <div className="text-xs font-normal md:hidden">
                          <Money
                            value={row.unrealized_gain}
                            privacy={privacy}
                            short
                            signed
                            showArrow
                            pct={row.unrealized_gain_pct}
                          />
                        </div>
                      </td>
                      <td className="num hidden md:table-cell">{row.pct !== null ? `${row.pct}%` : "—"}</td>
                      <td className="num hidden md:table-cell">
                        <Money
                          value={row.unrealized_gain}
                          privacy={privacy}
                          short
                          signed
                          showArrow
                          pct={row.unrealized_gain_pct}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <td>Total</td>
                    <td className="num hidden md:table-cell">
                      <Money value={data.total_invested} privacy={privacy} short />
                    </td>
                    <td className="num">
                      <Money value={data.net_worth} privacy={privacy} short />
                      <div className="text-xs font-normal md:hidden">
                        <Money
                          value={data.total_gain}
                          privacy={privacy}
                          short
                          signed
                          showArrow
                          pct={data.total_gain_pct}
                        />
                      </div>
                    </td>
                    <td className="num hidden md:table-cell">{Number(data.net_worth ?? 0) > 0 ? "100.0%" : "—"}</td>
                    <td className="num hidden md:table-cell">
                      <Money
                        value={data.total_gain}
                        privacy={privacy}
                        short
                        signed
                        showArrow
                        pct={data.total_gain_pct}
                      />
                    </td>
                  </tr>
                  {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                    <tr>
                      <td colSpan={5} className="text-sm font-normal text-ink-muted">
                        Unrealized gain includes a bonus-stripping tax adjustment of{" "}
                        <Money value={data.bonus_stripping_adjustment} privacy={privacy} short /> added to
                        bonus units' cost; invested stays what was paid.
                      </td>
                    </tr>
                  )}
                  <tr>
                    <td colSpan={5} className="text-sm font-normal">
                      <QualityBadge
                        quality={data.invested_quality}
                        subject="Asset allocation total"
                        compact
                      />
                    </td>
                  </tr>
                </tfoot>
              </table>
            </Card>
          </section>
  );
};
