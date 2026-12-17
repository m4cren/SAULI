"use client";

import { useState, type FormEvent } from "react";
import Button from "@/app/components/Button";
import Icon from "@/app/components/Icon";
import { PUBLIC_SEARCH_DRAFT_KEY } from "@/libs/claimant/publicDraft";

export default function PublicSearchPromptForm({ onSignIn }: { onSignIn: () => void }) {
  const [description, setDescription] = useState("");

  function requestSignIn() {
    try { sessionStorage.setItem(PUBLIC_SEARCH_DRAFT_KEY, description); } catch { /* Private browsing may deny storage. */ }
    onSignIn();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    requestSignIn();
  }

  return <form onSubmit={submit} className="client-card p-4">
    <label htmlFor="lost-description" className="mb-4 flex items-center gap-2 text-[19px] font-bold text-[#092b35]"><span aria-hidden="true" className="text-[24px] leading-none text-[#299f93]">✦</span>Ask SAULI</label>
    <textarea id="lost-description" rows={6} maxLength={501} value={description} onChange={(event) => { const value = event.target.value; setDescription(value); try { sessionStorage.setItem(PUBLIC_SEARCH_DRAFT_KEY, value); } catch { /* Private browsing may deny storage. */ } }} placeholder="Example: Black wallet with a small silver logo, last seen near the library on August 21." className="client-field resize-y bg-[#f1faf9] p-4 leading-[1.45]" />
    <div className="mb-4 mt-3 flex items-center justify-between gap-3">
      <div className="flex min-w-0 items-center gap-2"><button type="button" onClick={requestSignIn} className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-xl border border-[#c9dcdf] bg-white px-3 text-sm font-semibold text-[#0b474f] focus-visible:outline-2 focus-visible:outline-[#0b474f]"><Icon name="camera" size={18} />Add photo</button><span className="text-xs text-[#74858d]">Optional</span></div>
      <span aria-live="polite" className="shrink-0 text-xs text-[#74858d]">{description.length}/501</span>
    </div>
    <Button type="submit" className="client-primary-button w-full gap-2">Find my lost item <Icon name="search" size={22} /></Button>
  </form>;
}
