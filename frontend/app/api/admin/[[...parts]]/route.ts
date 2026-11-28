import { authSettings, authorizedBackend, privateHeaders, requireSameOrigin } from "@/lib/auth-server";
import { ApiError, projectSettings } from "@/lib/translation-server";

type Context = { params: Promise<{ parts?: string[] }> };
const userId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

async function handle(request: Request, { params }: Context) {
  try {
    const settings = await authSettings();
    if (request.method !== "GET") requireSameOrigin(request, settings);
    const { backend } = await projectSettings();
    const { request: api, role } = await authorizedBackend(backend, settings);
    if (role !== "admin") throw new ApiError("Administrator access is required.", 403);
    const { parts = [] } = await params;
    const [group, id = "", action] = parts;
    const method = request.method;
    const valid = (method === "GET" && !parts.length) ||
      (method === "POST" && parts.length === 1 && group === "members") ||
      (group === "members" && userId.test(id) && ((method === "PATCH" && parts.length === 2) ||
        (method === "POST" && parts.length === 3 && action === "password"))) ||
      (method === "PATCH" && parts.length === 3 && group === "jobs" && /^[0-9a-f]{32}$/.test(id) && action === "priority");
    if (!valid) throw new ApiError("Admin route not found.", 404);
    const body = method === "GET" ? undefined : await request.text();
    if (body && body.length > 8192) throw new ApiError("Request is too large.", 413);
    const response = await api("/admin" + (parts.length ? "/" + parts.join("/") : ""), {
      method, body, headers: body ? { "Content-Type": "application/json" } : undefined,
    });
    return Response.json(await response.json(), { status: response.status, headers: privateHeaders });
  } catch (error) {
    return Response.json({ detail: error instanceof ApiError ? error.message : "The admin request could not be completed." },
      { status: error instanceof ApiError ? error.status : 500, headers: privateHeaders });
  }
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
