import type { SVGProps } from "react";

export type Illustration = "bank" | "deposit" | "retrieve" | "main" | "angle" | "lock" | "unlock" | "door" | "closeDoor" | "check" | "warning" | "scan" | "wait";

export default function KioskIllustration({ kind, ...props }: SVGProps<SVGSVGElement> & { kind: Illustration }) {
  const object = <><path d="M16 30 36 19l20 11v25L36 66 16 55Z"/><path d="m16 30 20 11 20-11M36 41v25"/></>;
  return <svg viewBox="0 0 96 96" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...props}>
    {kind === "bank" && <><rect x="20" y="12" width="56" height="72" rx="5"/><path d="M48 12v72M40 46v10m16-10v10"/></>}
    {(kind === "deposit" || kind === "retrieve") && <><rect x="14" y="14" width="68" height="68" rx="8"/><path d="M14 48h68M48 14v68" opacity=".35"/><rect x="21" y="55" width="20" height="20" rx="3" fill="currentColor" opacity=".2"/><path d={kind === "deposit" ? "M62 8v31m-10-10 10 10 10-10" : "M62 39V8m-10 10 10-10 10 10"}/></>}
    {kind === "main" && <><path d="M12 27V12h15m42 0h15v15M12 69v15h15m42 0h15V69" opacity=".65"/><g transform="translate(12 6)">{object}</g></>}
    {kind === "angle" && <><g transform="translate(12 8) rotate(-24 36 43)">{object}</g><path d="M58 12c19 1 27 13 26 30m-10-10 10 10 9-12"/></>}
    {(kind === "lock" || kind === "unlock") && <><rect x="22" y="42" width="52" height="38" rx="8"/><path d={kind === "lock" ? "M33 42V30a15 15 0 0 1 30 0v12" : "M33 42V30a15 15 0 0 1 30 0"}/><circle cx="48" cy="58" r="3"/><path d="M48 61v7"/></>}
    {(kind === "door" || kind === "closeDoor") && <><rect x="18" y="12" width="56" height="72" rx="4"/><path d="M18 12 53 23v53L18 84Z" fill="currentColor" fillOpacity=".12"/><path d="M43 49h3"/><path d={kind === "closeDoor" ? "M84 31c-16 0-20 8-20 19m-6-8 6 8 8-6" : "M63 40c14-9 20-5 24 3m-10-2 10 2-2-10"}/></>}
    {kind === "check" && <><circle cx="48" cy="48" r="34"/><path d="m32 49 11 11 23-26" strokeWidth="5"/></>}
    {kind === "warning" && <><path d="m48 12 37 66H11Z"/><path d="M48 36v19m0 10v1" strokeWidth="5"/></>}
    {kind === "scan" && <><rect x="26" y="9" width="44" height="78" rx="8"/><path d="M42 16h12M43 79h10"/><path d="M34 33h10v10H34zm18 0h10v10H52zM34 51h10v10H34zm18 0h5v5h5v5H52z" strokeWidth="2.5"/><path d="M9 31V20h10m58 0h10v11M9 65v11h10m58 0h10V65" opacity=".65"/></>}
    {kind === "wait" && <><circle cx="48" cy="48" r="32" strokeDasharray="145 57" className="kiosk-spinner"/><path d="M48 31v17l12 8"/></>}
  </svg>;
}
