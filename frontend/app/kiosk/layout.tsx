import type { ReactNode } from "react";
import { cookies } from "next/headers";
import { kioskBackendUrl, kioskCookieName, kioskSession } from "@/libs/api/kiosk-server";
import type { AllSlotAvailability } from "@/libs/api/sauli";
import { KioskProvider } from "./_hooks/useKioskFlow";
import "./kiosk.css";

export default async function Layout({ children }: { children: ReactNode }) {
  const token = (await cookies()).get(kioskCookieName)?.value;
  let initialAvailability: AllSlotAvailability | null = null;
  let authenticated = false;
  if (token) {
    try {
      const response = await fetch(kioskBackendUrl("/api/storage-slots/availability/all"), {
        headers: { "X-Kiosk-Session": token }, cache: "no-store", signal: AbortSignal.timeout(5000),
      });
      if (response.ok) {
        initialAvailability = await response.json() as AllSlotAvailability;
        authenticated = true;
      } else if (response.status !== 401 && response.status !== 403) {
        authenticated = await kioskSession(token);
      }
    } catch {
      authenticated = await kioskSession(token);
    }
  }
  if (!authenticated) {
    return <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-5 p-8 text-[#0B474F]">
      <h1 className="text-3xl font-bold">Kiosk registration required</h1>
      <p>This station must be enrolled and approved by a SAULI administrator before it can scan or store items.</p>
      <p>Ask the station operator to start the registered Pi controller, then reload this page.</p>
    </main>;
  }
  return <KioskProvider initialAvailability={initialAvailability}>{children}</KioskProvider>;
}
