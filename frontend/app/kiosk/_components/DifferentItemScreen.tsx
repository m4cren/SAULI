"use client";

import Image from "next/image";
import Button from "@/app/components/Button";
import { useKiosk } from "../_hooks/useKioskFlow";
import FlowHeading from "./FlowHeading";

export default function DifferentItemScreen() {
  const kiosk = useKiosk();
  const { front, back } = kiosk.state.images;
  return <><FlowHeading flow="found" current={1} title="Check your two photos" subtitle="SAULI could not confirm that both photos show the same item." />
    <div className="kiosk-grid"><section className="kiosk-card grid grid-cols-2 gap-3 bg-[#edf8f6] p-3">{[[front, "Main view · Kept"], [back, "Second angle · Retake"]].map(([url, label]) => <div key={label} className="flex min-w-0 flex-col rounded-xl border border-[#d3e2e2] bg-white p-2"><h2 className="mb-2 text-center text-base font-bold">{label}</h2><div className="relative min-h-[200px] flex-1 overflow-hidden rounded-lg bg-[#eef3f4]">{url ? <Image src={url} fill unoptimized alt={label ?? "Captured side"} sizes="(max-width:900px) 40vw, 300px" className="object-contain" /> : null}</div></div>)}</section>
      <section className="kiosk-card flex flex-col p-5"><div className="grid grid-cols-2 gap-2 text-center text-sm"><span className="rounded-lg border border-[#28b5a7] bg-[#e4f8f4] p-2">✓ Main view captured</span><span className="rounded-lg border border-amber-500 bg-amber-50 p-2 text-amber-800">! Check both photos</span></div><div className="my-auto text-center"><h2 className="text-2xl font-bold">Show the same item clearly</h2><p className="mt-2 text-base">Compare both photos and retake the unclear side. For keys, spread out the blades and fob.</p></div><div className="grid grid-cols-2 gap-2"><Button type="button" variant="outline" onClick={() => kiosk.retakeSide("front")} className="kiosk-button">Retake main view</Button><Button type="button" onClick={() => kiosk.retakeSide("back")} className="kiosk-button kiosk-button-primary">Retake second angle</Button><Button type="button" variant="outline" onClick={kiosk.requestCancel} className="kiosk-button col-span-2">Cancel</Button></div></section></div>
  </>;
}
