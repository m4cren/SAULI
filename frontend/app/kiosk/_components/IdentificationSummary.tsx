"use client";

import Image from "next/image";
import Button from "@/app/components/Button";
import type { StorageSize } from "@/libs/storage/slots";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";
import ProcessingScreen from "./ProcessingScreen";
import KioskIllustration from "./KioskIllustration";

export default function IdentificationSummary() {
  const kiosk = useKiosk();
  const { review, foundLocation, storageSize } = kiosk.state;
  if (kiosk.busy) return <ProcessingScreen kind="storage" />;
  const summaryMentionsLocation = foundLocation.trim() && review.summary.toLowerCase().includes(foundLocation.trim().toLowerCase());
  return <><FlowHeading flow="found" current={2} compact title="Ready to store?" subtitle="Check your item and choose a storage size." />
    <div className="kiosk-grid kiosk-review-grid">
      <section className="kiosk-card kiosk-identified-item"><div className="kiosk-recognition-title">{kiosk.state.images.front && <div className="kiosk-recognition-image"><Image src={kiosk.state.images.front} fill unoptimized sizes="110px" alt="Your item" className="object-contain"/></div>}<h2>{review.name}</h2></div>
        <p className="kiosk-item-description">{review.summary}{!summaryMentionsLocation && foundLocation.trim() && <> Found at {foundLocation.trim()}.</>}</p>
        <div className="kiosk-item-tags">{[review.category, review.color, review.material].filter(Boolean).map((value, index) => <span key={`${index}-${value}`}>{value}</span>)}</div>
      </section>
      <section className="kiosk-card kiosk-review-form kiosk-size-panel"><KioskIllustration kind="deposit" className="kiosk-perspective-art"/><div><label htmlFor="storage-size">Choose the storage size</label><select id="storage-size" value={storageSize ?? ""} onChange={event => kiosk.setStorageSize(event.target.value as StorageSize)} className="w-full rounded-lg border border-[#9bb7ba] bg-white px-3 font-bold"><option value="" disabled>Choose a size</option><option value="pocket">Pocket-size</option><option value="medium">Medium-size</option></select></div>
        <p className="kiosk-size-availability">{!storageSize ? "Select a size to continue." : kiosk.availableCount === 0 ? "No space in this section." : kiosk.availableCount !== null ? `${kiosk.availableCount} available ${kiosk.availableCount === 1 ? "compartment" : "compartments"}` : kiosk.availabilityError ? "We will check space when you confirm." : "Checking available space…"}</p>
        {kiosk.state.error && <p role="alert" className="kiosk-notice">We could not continue. Please try again or ask staff for help.</p>}
        <div className="mt-auto grid gap-2"><Button type="button" onClick={kiosk.confirmFound} disabled={!storageSize || kiosk.availableCount === 0} className="kiosk-button kiosk-button-primary">Confirm &amp; store →</Button><Button type="button" variant="outline" onClick={kiosk.requestCancel} className="kiosk-button">Cancel</Button></div>
      </section>
    </div></>;
}
