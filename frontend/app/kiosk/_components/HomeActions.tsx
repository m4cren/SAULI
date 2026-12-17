"use client";
import BrandMark from "@/app/components/BrandMark";
import { useKiosk } from "../_hooks/useKioskFlow";
import KioskIllustration from "./KioskIllustration";

export default function HomeActions() {
  const { startFound, startRetrieve, homeCapacity } = useKiosk();
  const choices = [
    { title: "Found an item", detail: "Leave a lost item here for its owner.", kind: "deposit" as const, action: startFound, label: "Store a found item" },
    { title: "Retrieve my item", detail: "Collect your item using your retrieval QR code.", kind: "scan" as const, action: startRetrieve, label: "Scan my QR code" },
  ];
  return <main className="kiosk-main kiosk-home"><div className="kiosk-home-brand"><BrandMark large/><span>Campus lost &amp; found</span></div>
    <header><h1>How can we help you?</h1><p>Choose an option to get started.</p></header>
    <div className="kiosk-home-actions">{choices.map(({ title, detail, kind, action, label }) => <button key={kind} type="button" onClick={action} disabled={kind === "deposit" && homeCapacity !== "available"} className="kiosk-home-choice" data-choice={kind}><KioskIllustration kind={kind} className="kiosk-home-art"/><div><h2>{title}</h2><p>{detail}</p>{kind === "deposit" && homeCapacity !== "available" && <p role="status">{homeCapacity === "full" ? "All compartments are full." : homeCapacity === "unavailable" ? "Space information is unavailable. Please try again shortly." : "Checking available space…"}</p>}</div><span className="kiosk-home-cta">{label}<span aria-hidden="true">→</span></span></button>)}</div>
    <p className="kiosk-home-note">For safe personal items only. Please give cash, oversized or hazardous items to campus security.</p></main>;
}
