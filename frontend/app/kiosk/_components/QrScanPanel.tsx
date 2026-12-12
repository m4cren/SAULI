"use client";

import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";
import KioskQrScanner from "./KioskQrScanner";
import KioskIllustration from "./KioskIllustration";

export default function QrScanPanel() {
  const kiosk = useKiosk();
  return <div className="kiosk-qr-page"><FlowHeading flow="retrieve" current={1} compact title="Scan your retrieval QR code" subtitle="Hold your phone in front of the camera." />
    <div className="kiosk-grid kiosk-qr-grid"><KioskQrScanner onDecoded={(payload) => void kiosk.validatePayload(payload)} />
      <section className="kiosk-card kiosk-photo-guide"><div className="kiosk-photo-instruction"><KioskIllustration kind="scan" className="kiosk-perspective-art"/><h2>Show your QR code</h2><p>Open the code on your phone, increase brightness, and hold it steady inside the frame.</p><p className="kiosk-size-availability">We will scan it automatically.</p></div>
        {kiosk.state.error && <p role="alert" className="kiosk-notice">We could not read the code. Please try again or ask staff for help.</p>}
        <Button type="button" variant="outline" disabled={kiosk.busy} onClick={kiosk.reset} className="kiosk-button">Cancel</Button>
      </section></div></div>;
}
