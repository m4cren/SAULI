"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import BrandMark from "@/app/components/BrandMark";
import ClientHero from "@/app/components/ClientHero";
import MobilePageContainer from "@/app/components/MobilePageContainer";
import BottomNavigation from "@/app/components/BottomNavigation";
import SearchTip from "@/app/(claimant)/_components/SearchTip";
import PublicSearchPromptForm from "./PublicSearchPromptForm";

export default function PublicHome({ showSignIn }: { showSignIn: boolean }) {
  const [open, setOpen] = useState(showSignIn);
  const closeButton = useRef<HTMLButtonElement>(null);
  const signInLink = useRef<HTMLAnchorElement>(null);

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButton.current?.focus();
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
      if (event.key !== "Tab") return;
      const first = closeButton.current;
      const last = signInLink.current;
      if (!first || !last) return;
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => { document.removeEventListener("keydown", onKeyDown); previous?.focus(); };
  }, [open]);

  return <MobilePageContainer>
    <header className="client-header sticky top-0 z-20 flex h-[74px] shrink-0 items-center justify-between bg-white px-[21px] shadow-[0_2px_4px_rgba(0,0,0,0.16)]"><BrandMark />{showSignIn && <button type="button" onClick={() => setOpen(true)} className="min-h-11 rounded-lg px-3 text-sm font-semibold text-[#0b474f]">Sign in</button>}</header>
    <div className="flex-1">
      <ClientHero title="What did you lose?" subtitle="Describe what you remember and SAULI will search for possible matches." />
      <main className="client-content client-overlap pb-8">
        <PublicSearchPromptForm onSignIn={() => setOpen(true)} />
        <SearchTip />
        <section className="mt-6 px-2 text-sm leading-relaxed text-[#35545d]">
          <h2 className="font-bold text-[#092b35]">About SAULI</h2>
          <p className="mt-2">SAULI helps people search for lost belongings, review possible matches, report missing items, and retrieve verified items from a SAULI station.</p>
          <p className="mt-2">Sign in with Google to connect your searches, reports, and retrieval history to your account. SAULI uses your basic account identity, name, email, and available profile picture for authentication and account features.</p>
        </section>
        <nav aria-label="Information" className="mt-6 flex flex-wrap justify-center gap-x-4 gap-y-2 text-sm text-[#0b5f70]">
          <Link href="/privacy-policy">Privacy Policy</Link><Link href="/terms-of-service">Terms of Service</Link><Link href="/data-deletion">Data Deletion</Link>
        </nav>
        <p className="mt-4 text-center text-xs text-[#526570]">Questions? <a href="mailto:sauli.system@gmail.com" className="underline">sauli.system@gmail.com</a></p>
      </main>
    </div>
    <BottomNavigation />
    {open && showSignIn && <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#082c33]/55 p-4" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false); }}>
      <section role="dialog" aria-modal="true" aria-labelledby="signin-title" aria-describedby="signin-description" className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
        <div className="flex items-start justify-between gap-3"><BrandMark /><button ref={closeButton} type="button" aria-label="Close sign-in dialog" onClick={() => setOpen(false)} className="flex size-11 items-center justify-center rounded-lg text-2xl text-[#35545d] focus-visible:outline-2 focus-visible:outline-[#0b474f]">×</button></div>
        <h2 id="signin-title" className="mt-4 text-2xl font-bold text-[#092b35]">Sign in to SAULI</h2>
        <p id="signin-description" className="mt-2 text-sm leading-relaxed text-[#35545d]">Sign in to search, report, and retrieve your lost item.</p>
        <Link ref={signInLink} href="/auth/login" className="client-primary-button mt-6 flex w-full">Sign in</Link>
      </section>
    </div>}
  </MobilePageContainer>;
}
