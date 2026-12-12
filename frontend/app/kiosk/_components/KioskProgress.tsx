import Icon from "@/app/components/Icon";

export default function KioskProgress({ flow, current }: { flow: "found" | "retrieve"; current: number }) {
  const labels = flow === "found" ? ["Photos", "Details", "Store"] : ["Scan", "Locate", "Collect"];
  return <ol className="kiosk-flow-progress" aria-label={`${flow === "found" ? "Found item" : "Retrieval"} progress`}>{labels.map((label, i) => <li key={label} aria-current={i + 1 === current ? "step" : undefined} data-done={i + 1 < current}><span>{i + 1 < current ? <Icon name="check" size={18}/> : i + 1}</span>{label}</li>)}</ol>;
}
