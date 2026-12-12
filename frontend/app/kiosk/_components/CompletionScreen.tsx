"use client";
import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import KioskIllustration from "./KioskIllustration";

export default function CompletionScreen({ kind }: { kind: "stored" | "retrieved" | "noSlots" }) {
  const kiosk = useKiosk();
  const noSlots = kind === "noSlots";
  const size = kiosk.state.fullSize === "medium" ? "medium" : "pocket";
  const title = kind === "stored" ? "Item stored successfully" : kind === "retrieved" ? "Item retrieved successfully" : `The ${size} section is full`;
  const detail = kind === "stored" ? "Thank you for helping a fellow member of the campus community." : kind === "retrieved" ? "You're all set. Thank you for using SAULI." : "Please keep the item with you and surrender it to campus security.";
  return <div className="kiosk-center-screen"><section className="kiosk-result-card kiosk-card" data-result={noSlots ? "warning" : "success"}><span className="kiosk-success-icon"><KioskIllustration kind={noSlots ? "warning" : "check"}/></span><p className="kiosk-eyebrow">{noSlots ? "No space available" : "All done"}</p><h1>{title}</h1><p>{detail}</p>{kind === "stored" && kiosk.state.assignment && <span className="kiosk-result-slot">Stored in {kiosk.state.assignment.slot_code}</span>}<Button type="button" onClick={kiosk.reset} className="kiosk-button kiosk-button-primary">Return to home →</Button></section></div>;
}
