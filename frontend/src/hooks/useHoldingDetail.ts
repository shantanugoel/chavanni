import { useEffect, useState } from "react";
import type { components } from "../api/schema";
import { apiJson } from "../lib/api";

type AuthStatusResponse = components["schemas"]["AuthStatusResponse"];
type HoldingDetailResponse = components["schemas"]["HoldingDetailResponse"];

/** Loads the open holding detail panel's data for the selected instrument. */
export function useHoldingDetail(
  auth: AuthStatusResponse | null,
  selectedInstrumentId: number | null,
  selectedPan: string,
  dataEpoch: number
) {
  const [holdingDetail, setHoldingDetail] = useState<HoldingDetailResponse | null>(null);

  useEffect(() => {
    if (!auth?.authenticated || selectedInstrumentId === null) {
      setHoldingDetail(null);
      return;
    }
    const ac = new AbortController();
    const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
    apiJson<HoldingDetailResponse>(`/api/holdings/${selectedInstrumentId}${qs}`, {
      signal: ac.signal,
    })
      .then((res) => {
        if (!ac.signal.aborted) setHoldingDetail(res);
      })
      .catch((err) => {
        if ((err as { name?: string })?.name !== "AbortError") setHoldingDetail(null);
      });
    return () => ac.abort();
  }, [auth, selectedInstrumentId, selectedPan, dataEpoch]);

  return { holdingDetail, setHoldingDetail };
}
