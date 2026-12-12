import KioskProgress from "./KioskProgress";

export default function FlowHeading({ title, subtitle, flow, current, compact = false }: { title: string; subtitle: string; flow: "found" | "retrieve"; current: number; compact?: boolean }) {
  return <header className={`kiosk-flow-heading ${compact ? "kiosk-heading-compact" : ""}`}><div className="min-w-0"><p className="kiosk-eyebrow">SAULI / {flow === "found" ? "Found item" : "Retrieval"}</p><h1>{title}</h1><p className="kiosk-heading-subtitle">{subtitle}</p></div><KioskProgress flow={flow} current={current}/></header>;
}
