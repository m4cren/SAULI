"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import ClientHero from "@/app/components/ClientHero";
import KioskIllustration from "@/app/kiosk/_components/KioskIllustration";
import { useClaimant } from "@/hooks/useClaimant";

const messages = [
  "Searching for your lost item…",
  "Comparing item descriptions…",
  "Finding possible matches…",
];

export default function SearchProcessingPage() {
  const { state, runSearch, beginSearch } = useClaimant();
  const router = useRouter();
  const [messageIndex, setMessageIndex] = useState(0);

  useEffect(() => {
    if (state.searchStatus === "searching") void runSearch();
  }, [state.searchStatus, state.searchRunId, runSearch]);

  useEffect(() => {
    if (state.searchStatus === "results" || state.searchStatus === "empty") {
      router.replace("/search/results");
    }
  }, [state.searchStatus, router]);

  useEffect(() => {
    if (state.searchStatus !== "searching") return;
    const interval = window.setInterval(() => setMessageIndex((index) => (index + 1) % messages.length), 3000);
    return () => window.clearInterval(interval);
  }, [state.searchStatus]);

  return <>
    <ClientHero title="Searching SAULI" subtitle="We’re checking available items for a possible match." backHref="/search/filters" backLabel="Edit details" />
    <main className="client-content client-overlap pb-10">
      <section className="client-card flex flex-col items-center gap-5 p-6 text-center" aria-live="polite">
        {state.searchStatus === "searching" || state.searchStatus === "results" || state.searchStatus === "empty" ? <>
          <span className="client-processing-icon"><KioskIllustration kind="wait" className="size-20" /></span>
          <h1 className="text-xl font-bold text-[#0b474f]">{messages[messageIndex]}</h1>
          <p className="text-sm text-[#526570]">Keep this page open while SAULI checks the results.</p>
          <div className="client-loading-track" aria-hidden="true"><span /></div>
        </> : state.searchStatus === "error" ? <>
          <h1 className="text-xl font-bold text-[#0b474f]">Search could not be completed</h1>
          <p role="alert" className="text-sm text-red-700">{state.searchError}</p>
          <button type="button" className="client-primary-button w-full" onClick={() => beginSearch(state.filters)}>Try again</button>
          <Link href="/search/filters" className="client-secondary-button w-full">Edit details</Link>
        </> : state.searchStatus === "idle" ? <>
          <p className="text-sm text-[#526570]">Start a search to see possible matches.</p>
          <Link href="/search/filters" className="client-primary-button w-full">Enter search details</Link>
        </> : null}
      </section>
    </main>
  </>;
}
