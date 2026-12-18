import KioskIllustration from "./KioskIllustration";
import KioskProgress from "./KioskProgress";

export default function ProcessingScreen({ kind }: { kind: "identify" | "qr" | "storage" }) {
  return <div className="kiosk-center-screen"><section role="status" aria-live="polite" className="kiosk-result-card kiosk-card"><KioskProgress flow={kind === "qr" ? "retrieve" : "found"} current={2}/><span className="kiosk-success-icon kiosk-processing-icon"><KioskIllustration kind="wait"/></span><h1>{kind === "identify" ? "Identifying your item…" : kind === "storage" ? "Preparing compartment…" : "Checking your QR code and preparing compartment…"}</h1><p>Please wait a moment. Keep the door closed until it unlocks.</p><div className="kiosk-loading-track" aria-hidden="true"><span/></div></section></div>;
}
