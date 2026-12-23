import HardwareDebugPanel from "./_components/HardwareDebugPanel";
import { redirect } from "next/navigation";
import { createClient } from "@/libs/supabase/server";

export const metadata = { title: "Hardware Debug | SAULI" };

export default async function HardwareDebugPage() {
  const { data } = await (await createClient()).auth.getUser();
  const user = data.user;
  if (!user || user.id !== process.env.SAULI_ADMIN_USER_ID || user.app_metadata?.sauli_role !== "admin") redirect("/auth/admin");
  return <HardwareDebugPanel />;
}
