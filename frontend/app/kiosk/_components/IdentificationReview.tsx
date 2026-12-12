"use client";

import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";
import ImagePairPreview from "./ImagePairPreview";
import ProcessingScreen from "./ProcessingScreen";

export default function IdentificationReview() {
  const kiosk = useKiosk();
  const { front, back } = kiosk.state.images;
  if (!front || !back) return null;
  if (kiosk.busy) return <ProcessingScreen kind="storage" />;
  return <><FlowHeading flow="found" current={2} compact title="Is this information correct?" subtitle="Check the description and add any corrections." />
    <div className="kiosk-grid kiosk-review-grid">
      <section className="kiosk-card kiosk-review-content"><ImagePairPreview front={front} back={back}/><div className="kiosk-review-description"><h2>Item description</h2><p>{kiosk.state.review.summary}</p></div></section>
      <section className="kiosk-card kiosk-review-form"><div><label htmlFor="review-location">Where was the item found?</label><input id="review-location" required maxLength={200} value={kiosk.state.foundLocation} onChange={event => kiosk.setLocation(event.target.value)} placeholder="e.g. Campus gym" className="w-full rounded-lg border border-[#b8ccd0] bg-white px-3 focus-visible:outline-2 focus-visible:outline-[#0b474f]" /></div>
        <div><label htmlFor="correction-note">Anything to correct? <span>(optional)</span></label><textarea id="correction-note" maxLength={1500} value={kiosk.state.correctionNote} onChange={event => kiosk.setCorrectionNote(event.target.value)} rows={2} placeholder="Describe what needs to be corrected" className="w-full resize-y rounded-lg border border-[#b8ccd0] bg-white px-3 py-2 focus-visible:outline-2 focus-visible:outline-[#0b474f]" /></div>
        {kiosk.state.error && <p role="alert" className="kiosk-notice">We could not continue. Please try again or ask staff for help.</p>}
        <Button type="button" onClick={kiosk.saveReview} disabled={!kiosk.state.foundLocation.trim()} className="kiosk-button kiosk-button-primary mt-auto">Confirm item details →</Button>
      </section>
    </div></>;
}
