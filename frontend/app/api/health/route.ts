import { backendRequest, projectSettings } from "@/lib/translation-server";

export async function GET() {
  try {
    const { backend } = await projectSettings();
    await backendRequest(backend, "/health", { signal: AbortSignal.timeout(3000) });
    return Response.json({ status: "ok" }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json({ status: "unavailable" }, { status: 503 });
  }
}
