export const dynamic = "force-dynamic";
import { createClient } from "@/libs/supabase/server";

export async function GET() {
  const { data } = await (await createClient()).auth.getUser();
  const user = data.user;
  if (!user || user.id !== process.env.SAULI_ADMIN_USER_ID || user.app_metadata?.sauli_role !== "admin") {
    return Response.json({ error: "Forbidden" }, { status: 403 });
  }
  const origin = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
  try {
    const response = await fetch(`${origin}/api/hardware/public`, {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error("backend_unavailable");
    return Response.json(await response.json(), { headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ error: "Hardware status is unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
