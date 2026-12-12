"use client";

import { useEffect, useRef } from "react";
import Button from "@/app/components/Button";
import Icon from "@/app/components/Icon";
import CompartmentMap from "./CompartmentMap";
import { describeDoor } from "./workflowPresentation";
import { useKiosk } from "../_hooks/useKioskFlow";
import DesktopTestControls from "./DesktopTestControls";
import SensorSimulationControls from "./SensorSimulationControls";

export default function StatusModal({ type }: { type: "cancel" | "wrongPlacement" | "wrongItem" }) {
  const kiosk = useKiosk();
  const modalRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const oldOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const focusable = () => Array.from(modalRef.current?.querySelectorAll<HTMLElement>("button, summary") ?? []).filter((item) => !item.hasAttribute("disabled"));
    (focusable()[0] ?? modalRef.current)?.focus();
    function trap(event: KeyboardEvent) {
      if (event.key === "Escape") { event.preventDefault(); return; }
      if (event.key !== "Tab") return;
      const items = focusable();
      const index = items.indexOf(document.activeElement as HTMLElement);
      if (!items.length) { event.preventDefault(); return; }
      if (event.shiftKey && index <= 0) { event.preventDefault(); items[items.length - 1].focus(); }
      else if (!event.shiftKey && index === items.length - 1) { event.preventDefault(); items[0].focus(); }
    }
    document.addEventListener("keydown", trap, true);
    return () => { document.removeEventListener("keydown", trap, true); document.body.style.overflow = oldOverflow; previousFocus?.focus(); };
  }, []);

  const cancel = type === "cancel";
  const wrongPlacement = type === "wrongPlacement";
  const intended = kiosk.state.validatedRetrieval;
  const assignedCompartment = kiosk.state.assignment?.slot_code ?? "the assigned position";
  const wrongCompartment = kiosk.state.wrongSlot ?? "another position";
  const assignedItemWasRemoved = wrongPlacement && wrongCompartment === assignedCompartment;
  const target = wrongPlacement ? kiosk.state.assignment?.slot_code : intended?.slot_code;
  const section = target?.startsWith("P-") ? "Pocket-size" : "Medium-size";
  return <div className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-[#092e38]/65 p-3">
    <div ref={modalRef} tabIndex={-1} role="alertdialog" aria-modal="true" aria-labelledby="kiosk-modal-title" aria-describedby="kiosk-modal-description" className={`kiosk-warning-dialog ${cancel ? "kiosk-cancel-dialog" : ""}`}>
      <div className="kiosk-warning-message"><span className="kiosk-warning-icon"><Icon name="warning" size={32}/></span><h2 id="kiosk-modal-title">{cancel ? "Return to home?" : assignedItemWasRemoved ? "Place the item back" : wrongPlacement ? "Check the placement" : "Please return the item"}</h2>
      <p id="kiosk-modal-description">{cancel ? "Your photos and details will be discarded." : assignedItemWasRemoved ? `Return your item to ${assignedCompartment}.` : wrongPlacement ? `Keep your item in ${assignedCompartment}. Return ${wrongCompartment} to how it was.` : `Return the item to ${wrongCompartment}. Collect only your item from ${intended?.slot_code ?? "the assigned compartment"}.`}</p>
      {!cancel && <p className="kiosk-warning-wait" role="status"><span className="kiosk-spinner"/>Waiting for correction…</p>}</div>
      {!cancel && <CompartmentMap slots={kiosk.slots} assignedCode={target} section={section} door={describeDoor(kiosk)} wrongCode={kiosk.state.wrongSlot} compact/>}
      {!cancel && <div className="kiosk-warning-tests"><SensorSimulationControls inModal/><DesktopTestControls inModal/></div>}
      {cancel && <div className="kiosk-cancel-actions"><Button type="button" variant="outline" onClick={kiosk.stay} className="kiosk-button">Keep working</Button><Button type="button" onClick={kiosk.reset} className="kiosk-button kiosk-button-primary">Discard &amp; return home</Button></div>}
    </div>
  </div>;
}
