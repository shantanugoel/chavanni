import React from "react";
import type { components } from "../../api/schema";
import { QualityBadge } from "../common/QualityBadge";
import { Money } from "../money/Money";
import { overviewPalette } from "../../lib/overview";
import { ScrollArea } from "../ui/ScrollArea";
import { Swatch } from "../ui/Meter";

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewAllocationTable: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
}> = ({ data, privacy }) => {
  const assetPalette = overviewPalette();
  return (
          <section className="space-y-2">
            <h2 className="text-md font-medium">Asset allocation summary</h2>
            <ScrollArea label="Asset allocation table" frame="card">
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Bucket</th>
                    <th className="num">Invested</th>
                    <th className="num">Current value</th>
                    <th className="num">Weight</th>
                    <th className="num">Unrealized gain</th>
                  </tr>
                </thead>
                <tbody>
                  {data.allocation_rows.map((row, idx) => (
                    <tr key={row.label}>
                      <td className="font-medium">
                        <span className="inline-flex items-center gap-2">
                          <Swatch color={assetPalette[idx % assetPalette.length]} />
                          <span>{row.label}</span>
                        </span>
                      </td>
                      <td className="num">
                        <span className="inline-flex items-center justify-end gap-1 flex-wrap">
                          <Money value={row.cost_basis} privacy={privacy} />
                          <QualityBadge
                            quality={row.quality}
                            subject={`${row.label} allocation`}
                            compact
                          />
                        </span>
                      </td>
                      <td className="num font-medium">
                        <Money value={row.market_value} privacy={privacy} />
                      </td>
                      <td className="num">{row.pct !== null ? `${row.pct}%` : "—"}</td>
                      <td className="num">
                        <Money
                          value={row.unrealized_gain}
                          privacy={privacy}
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
                    <td className="num">
                      <Money value={data.total_invested} privacy={privacy} />
                    </td>
                    <td className="num">
                      <Money value={data.net_worth} privacy={privacy} />
                    </td>
                    <td className="num">{Number(data.net_worth ?? 0) > 0 ? "100.0%" : "—"}</td>
                    <td className="num">
                      <Money
                        value={data.total_gain}
                        privacy={privacy}
                        signed
                        showArrow
                        pct={data.total_gain_pct}
                      />
                    </td>
                  </tr>
                  {Number(data.bonus_stripping_adjustment ?? "0") > 0 && (
                    <tr>
                      <td colSpan={5} className="text-xs font-normal text-ink-muted">
                        Unrealized gain includes a bonus-stripping tax adjustment of{" "}
                        <Money value={data.bonus_stripping_adjustment} privacy={privacy} /> added to
                        bonus units' cost; invested stays what was paid.
                      </td>
                    </tr>
                  )}
                  <tr>
                    <td colSpan={5} className="text-xs font-normal">
                      <QualityBadge
                        quality={data.invested_quality}
                        subject="Asset allocation total"
                        compact
                      />
                    </td>
                  </tr>
                </tfoot>
              </table>
            </ScrollArea>
          </section>
  );
};
