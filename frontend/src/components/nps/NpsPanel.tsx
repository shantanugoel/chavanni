import React, { useCallback, useEffect, useState } from "react";
import { apiJson } from "../../lib/api";
import { NpsAccountForm } from "./NpsAccountForm";
import { NpsChargeForm } from "./NpsChargeForm";
import { NpsContributionForm } from "./NpsContributionForm";
import { NpsNavForm } from "./NpsNavForm";
import { NpsSchemeChangeForm } from "./NpsSchemeChangeForm";
import { NpsSummary } from "./NpsSummary";
import type { MetaResponse, NpsSummaryResponse } from "./npsShared";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { SegmentedControl } from "../ui/SegmentedControl";
import { ChevronDownIcon, ChevronUpIcon } from "../ui/icons";

export interface NpsPanelProps {
  privacy: boolean;
  selectedPan?: string;
  onChanged?: () => Promise<void> | void;
}

type FormTab = "account" | "contribution" | "change" | "charge" | "nav";

const NpsPanel: React.FC<NpsPanelProps> = ({ privacy, selectedPan, onChanged }) => {
  const [open, setOpen] = useState(false);
  const [formTab, setFormTab] = useState<FormTab>("account");
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [summary, setSummary] = useState<NpsSummaryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [feedBusy, setFeedBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const qs = selectedPan ? `?pan_id=${encodeURIComponent(selectedPan)}` : "";
      const [m, s] = await Promise.all([
        apiJson<MetaResponse>("/api/meta"),
        apiJson<NpsSummaryResponse>(`/api/nps/summary${qs}`),
      ]);
      setMeta(m);
      setSummary(s);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load NPS data");
    }
  }, [selectedPan]);

  useEffect(() => {
    void load();
  }, [load]);

  const pans = meta?.pans ?? [];
  const accounts = summary?.accounts ?? [];
  const holdings = summary?.holdings ?? [];
  const events = summary?.events ?? [];
  const fallbackPan = useCallback(
    (m: MetaResponse | null) => {
      if (!m) return "";
      const selected = selectedPan
        ? m.pans.find((p) => p.pan_id === selectedPan)
        : m.pans.find((p) => p.is_primary) || m.pans[0];
      return selected?.pan || "";
    },
    [selectedPan]
  );

  const refresh = async () => {
    await onChanged?.();
    await load();
  };
  const onSaved = async (message: string) => {
    setError(null);
    setNotice(message);
    await refresh();
  };
  const onError = (message: string) => {
    setNotice(null);
    setError(message);
  };

  const toggleFeed = async (next: boolean) => {
    setFeedBusy(true);
    try {
      await apiJson("/api/nps/nav-feed", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
      setError(null);
      setNotice(
        next
          ? "Automatic NPS NAV download is on. Chavanni will fetch the public daily file from Protean eGov."
          : "Automatic NPS NAV download is off."
      );
      await refresh();
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not change the NPS NAV feed");
    } finally {
      setFeedBusy(false);
    }
  };

  return (
    <section className="cv-card p-3.5 sm:p-4 space-y-3" aria-label="NPS holdings">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="text-base font-medium flex items-center gap-2">
            NPS (National Pension System)
            <Badge>
              {holdings.length} scheme{holdings.length === 1 ? "" : "s"}
            </Badge>
          </h2>
        </div>
        <Button
          onClick={() => setOpen((v) => !v)}
          variant="secondary"
          size="sm"
          aria-expanded={open}
        >
          {open ? <ChevronUpIcon className="w-3.5 h-3.5" /> : <ChevronDownIcon className="w-3.5 h-3.5" />}
          <span>Add or manage NPS</span>
        </Button>
      </div>

      <NpsSummary
        accounts={accounts}
        holdings={holdings}
        events={events}
        privacy={privacy}
        taxNote={summary?.tax_note || "NPS tax isn't supported yet"}
        feedEnabled={!!summary?.nav_feed_enabled}
        feedBusy={feedBusy}
        onToggleFeed={toggleFeed}
      />

      {open && (
        <div className="space-y-3 border-t border-rule pt-3">
          <SegmentedControl
            ariaLabel="NPS entry type"
            value={formTab}
            onChange={setFormTab}
            options={[
              { value: "account", label: "Add account" },
              { value: "contribution", label: "Contribution" },
              { value: "change", label: "Scheme change" },
              { value: "charge", label: "Charge" },
              { value: "nav", label: "Enter NAV" },
            ]}
          />
          {error && (
            <div
              role="alert"
              className="p-2 rounded-sm border border-error bg-error-soft text-error text-xs"
            >
              {error}
            </div>
          )}
          {notice && (
            <div className="p-2 rounded-sm border border-gain/50 bg-gain-soft text-xs">
              {notice}
            </div>
          )}
          {formTab === "account" && (
            <NpsAccountForm
              key={fallbackPan(meta)}
              pans={pans}
              initialPan={fallbackPan(meta)}
              onSaved={onSaved}
              onError={onError}
            />
          )}
          {formTab === "contribution" && (
            <NpsContributionForm accounts={accounts} onSaved={onSaved} onError={onError} />
          )}
          {formTab === "change" && (
            <NpsSchemeChangeForm
              accounts={accounts}
              holdings={holdings}
              onSaved={onSaved}
              onError={onError}
            />
          )}
          {formTab === "charge" && (
            <NpsChargeForm
              accounts={accounts}
              holdings={holdings}
              onSaved={onSaved}
              onError={onError}
            />
          )}
          {formTab === "nav" && (
            <NpsNavForm holdings={holdings} onSaved={onSaved} onError={onError} />
          )}
        </div>
      )}
    </section>
  );
};

export default NpsPanel;
