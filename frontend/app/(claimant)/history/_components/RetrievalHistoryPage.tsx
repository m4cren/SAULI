"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Icon from "@/app/components/Icon";
import { getPublicRetrievalHistory, type PublicRetrievalRecord } from "@/libs/api/sauli";
import { formatDateTime } from "@/libs/claimant/format";

type Filter = "all" | "month" | "search";

function HistoryCard({ record }: { record: PublicRetrievalRecord }) {
  return <article className="client-card flex min-w-0 items-start gap-4 rounded-[22px] p-4 sm:p-5">
    <span aria-hidden="true" className="mt-2 flex size-11 shrink-0 items-center justify-center rounded-full bg-[#ddf7f4] text-[#159f95]"><Icon name="check" size={25} /></span>
    <div className="min-w-0 flex-1">
      <p className="text-xs font-bold uppercase tracking-[0.07em] text-[#159f95]">Retrieved</p>
      <h2 className="mt-1 break-words text-[17px] font-bold leading-snug text-[#101d39]">{record.item_label}</h2>
      <p className="mt-2 text-sm font-semibold text-[#101d39]">{formatDateTime(record.retrieved_at)}</p>
    </div>
  </article>;
}

export default function RetrievalHistoryPage() {
  const [history, setHistory] = useState<PublicRetrievalRecord[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const pending = useRef(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const generation = useRef(0);
  const monthParts = new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Manila", year: "numeric", month: "2-digit" }).formatToParts(new Date());
  const month = `${monthParts.find((part) => part.type === "year")?.value}-${monthParts.find((part) => part.type === "month")?.value}`;
  const requestFilter = useMemo(() => filter === "month" ? { month } : filter === "search" ? { searchDate: query } : undefined, [filter, month, query]);

  function resetPage() {
    generation.current += 1;
    pending.current = false;
    setHistory([]);
    setHasMore(false);
    setLoadingMore(false);
    setLoading(true);
    setError(null);
  }

  useEffect(() => {
    let active = true;
    void getPublicRetrievalHistory(0, 20, requestFilter).then((page) => {
      if (!active) return;
      setHistory(page.items);
      setHasMore(page.has_more);
      setError(null);
    }).catch(() => {
      if (active) { setHistory([]); setError("Retrieval history is unavailable. Try again."); }
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [retry, requestFilter]);

  async function loadMore() {
    if (!hasMore || pending.current) return;
    const requestGeneration = generation.current;
    pending.current = true;
    setLoadingMore(true);
    try {
      const page = await getPublicRetrievalHistory(history.length, 20, requestFilter);
      if (requestGeneration !== generation.current) return;
      setHistory((current) => [...current, ...page.items]);
      setHasMore(page.has_more);
      setError(null);
    } catch { if (requestGeneration === generation.current) setError("More records could not be loaded. Try again."); }
    finally { if (requestGeneration === generation.current) { pending.current = false; setLoadingMore(false); } }
  }

  return <>
    <header className="client-hero">
      <div className="client-hero-body">
        <p className="text-xs font-semibold uppercase tracking-[0.2em] text-[#b8fff3]">Audit trail</p>
        <h1 className="mt-3 text-[clamp(2.2rem,9vw,3.2rem)] font-bold leading-[1.08] text-white">Retrieval history</h1>
        <p className="mt-3 max-w-[38ch] text-base leading-relaxed text-white/85">Completed item releases from the SAULI container. Personal details and compartment locations stay private.</p>
      </div>
    </header>
    <main className="client-content client-overlap min-w-0 pb-24">
      <div className="client-card min-w-0 rounded-[28px] p-4 sm:p-5">
        <div role="group" aria-label="Filter retrieval history" className="grid min-w-0 grid-cols-3 gap-2">
          {([['all', 'All records'], ['month', 'This month'], ['search', 'Search']] as const).map(([value, label]) => (
            <button key={value} type="button" aria-pressed={filter === value} onClick={() => { if (filter !== value) { resetPage(); setFilter(value); } }} className={`min-h-11 min-w-0 rounded-full border px-1.5 text-[12px] font-semibold leading-tight focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#0B474F] sm:text-sm ${filter === value ? "sauli-gradient border-transparent text-white" : "border-[#cbe6e5] bg-white text-[#4a5871]"}`}>{value === "search" && <Icon name="search" size={17} className="mr-1 inline-block align-middle" />}{label}</button>
          ))}
        </div>
        {filter === "search" && <div className="mt-4"><label htmlFor="history-query" className="mb-2 block text-sm font-semibold text-[#102d42]">Search by date</label><input id="history-query" type="date" value={query} onChange={(event) => { resetPage(); setQuery(event.target.value); }} className="client-field" /></div>}
      </div>

      <div aria-live="polite" className="mt-5 space-y-4">
        {loading && <p role="status" className="client-card rounded-[22px] p-6 text-center text-sm text-[#526174]">Loading retrieval history…</p>}
        {!loading && error && <div role="alert" className="client-card rounded-[22px] p-6 text-sm text-red-700"><p>{error}</p><button type="button" className="mt-2 min-h-11 font-semibold underline underline-offset-4" onClick={() => { if (history.length) void loadMore(); else { resetPage(); setRetry((value) => value + 1); } }}>Retry</button></div>}
        {!loading && !error && history.map((record) => <HistoryCard key={record.id} record={record} />)}
        {!loading && !error && history.length === 0 && <div className="client-card rounded-[22px] p-6 text-center text-sm text-[#526174]">{filter === "all" ? "No retrieval records yet." : "No retrieval records match this filter."}</div>}
        {!loading && hasMore && <button type="button" disabled={loadingMore} onClick={() => void loadMore()} className="client-secondary-button w-full">{loadingMore ? "Loading…" : "Load more records"}</button>}
      </div>
    </main>
  </>;
}
