import { authSettings, authorizedBackend, privateHeaders, requireSameOrigin } from "@/lib/auth-server";
import { ApiError, projectSettings, publicBatch, publicProgress } from "@/lib/translation-server";
import { maxUploadBytes } from "@/lib/translation";
import type { Batch, BatchSummary, HistoryPage } from "@/lib/translation";

type Context = { params: Promise<{ parts?: string[] }> };
const maxRequestBytes = maxUploadBytes + 1024 * 1024;

function reply(error: unknown) {
  if (error instanceof ApiError) return Response.json({ detail: error.message }, { status: error.status, headers: privateHeaders });
  console.error(error);
  return Response.json({ detail: "The local translation request could not be completed." }, { status: 500, headers: privateHeaders });
}

export async function GET(request: Request, { params }: Context) {
  const response = await readTranslation(request, { params });
  for (const [header, value] of Object.entries(privateHeaders)) response.headers.set(header, value);
  return response;
}

async function readTranslation(request: Request, { params }: Context) {
  try {
    const { parts = [] } = await params;
    const { backend } = await projectSettings();
    const { request: api } = await authorizedBackend(backend, await authSettings());
    if (parts.length === 1 && ["review-inbox", "monthly-usage", "language-presets"].includes(parts[0])) {
      const cursor = new URL(request.url).searchParams.get("cursor");
      const query = parts[0] === "review-inbox" && cursor ? "?" + new URLSearchParams({ cursor }) : "";
      return Response.json(await (await api("/" + parts[0] + query)).json());
    }
    if (parts.length === 0) {
      const response = await api("/inputs");
      const settings = await response.json();
      return Response.json({ maxFiles: settings.max_batch_size, remainingImages: settings.remaining_images ?? null });
    }
    if (parts.length === 1 && parts[0] === "latest") {
      const recent: { id: string }[] = await (await api("/batches?limit=1")).json();
      if (!recent.length) return Response.json({ batch: null });
      const latest = await api("/batches/" + recent[0].id);
      return Response.json({ batch: publicBatch(await latest.json()) });
    }
    if (parts.length === 1 && parts[0] === "history") {
      const params = new URL(request.url).searchParams;
      const before = params.get("before");
      const filename = params.get("q")?.trim();
      if (filename && filename.length > 255) throw new ApiError("Search text is too long.", 400);
      if (before !== null && !/^[a-f0-9]{32}$/.test(before)) {
        throw new ApiError("Invalid history cursor.", 400);
      }
      const pageSize = 15;
      const query = new URLSearchParams({ limit: String(pageSize + 1) });
      if (before) query.set("before", before);
      if (filename) query.set("q", filename);
      const rows: BatchSummary[] = await (await api("/batches?" + query)).json();
      const batches = rows.slice(0, pageSize).map(({ id, source_language, target_language, status, total, created_at, first_filename }) => ({
        id, source_language, target_language, status, total, created_at, first_filename,
      }));
      const page: HistoryPage = { batches, next: rows.length > pageSize ? batches[pageSize - 1].id : null };
      return Response.json(page, { headers: { "Cache-Control": "no-store" } });
    }
    const [id, action, position] = parts;
    if (!/^[a-f0-9]{32}$/.test(id)) throw new ApiError("Batch not found.", 404);
    const url = "/batches/" + id;
    if (parts.length === 2 && action === "progress") {
      const response = await api(url + "/progress");
      return Response.json(publicProgress(await response.json()), { headers: privateHeaders });
    }
    if (parts.length === 2 && action === "archive") {
      const params = new URL(request.url).searchParams;
      const prepare = params.get("prepare") === "1";
      const approved = params.get("approved") === "1";
      const query = new URLSearchParams({ prepare: String(prepare), approved_only: String(approved) });
      const archive = await api(url + "/png-zip?" + query, {
        signal: AbortSignal.timeout(300000),
      });
      if (prepare) return new Response(null, { status: 204 });
      const headers = new Headers({
        "Content-Type": "application/zip",
        "Content-Disposition": 'attachment; filename="' + (approved ? "approved-" : "translated-") + id + '.zip"',
        "Cache-Control": "no-store",
      });
      const size = archive.headers.get("Content-Length");
      if (size) headers.set("Content-Length", size);
      return new Response(archive.body, { headers });
    }
    if (parts.length === 2 && action === "report") {
      const report = await api(url + "/report/csv");
      return new Response(report.body, { headers: {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": 'attachment; filename="' + id + '.csv"',
      } });
    }
    if (parts.length === 3 && action === "original" && /^\d+$/.test(position)) {
      const image = await api(url + "/images/" + position + "/original");
      return new Response(image.body, {
        headers: { "Content-Type": image.headers.get("Content-Type") ?? "application/octet-stream" },
      });
    }
    const result = await api(url);
    const batch: Batch = await result.json();
    if (parts.length === 1) return Response.json(publicBatch(batch));
    if (parts.length !== 3 || action !== "image" || !/^\d+$/.test(position)) {
      throw new ApiError("Image not found.", 404);
    }
    const image = batch.images.find((row) => row.position === Number(position));
    if (!image?.output_path) throw new ApiError("Image not found.", 404);
    if (image.status === "needs_review") {
      const candidate = await api(url + "/images/" + position + "/candidate");
      return new Response(candidate.body, {
        headers: { "Content-Type": candidate.headers.get("Content-Type") ?? "application/octet-stream" },
      });
    }
    if (image.status === "succeeded" || image.status === "reused") {
      const result = await api(url + "/images/" + position + "/result");
      return new Response(result.body, { headers: {
        "Content-Type": result.headers.get("Content-Type") ?? "application/octet-stream",
      } });
    }
    throw new ApiError("Image not found.", 404);
  } catch (error) {
    return reply(error);
  }
}

export async function DELETE(request: Request, { params }: Context) {
  try {
    const { parts = [] } = await params;
    const [id, action, position] = parts;
    const auth = await authSettings();
    requireSameOrigin(request, auth);
    if (parts.length !== 3 || !/^[a-f0-9]{32}$/.test(id) || action !== "image" || !/^\d+$/.test(position)) {
      throw new ApiError("Result not found.", 404);
    }
    const { backend } = await projectSettings();
    const { request: api } = await authorizedBackend(backend, auth);
    const response = await api(`/batches/${id}/images/${position}/result`, { method: "DELETE" });
    return Response.json(publicBatch(await response.json()), { headers: privateHeaders });
  } catch (error) {
    return reply(error);
  }
}

export async function POST(request: Request, { params }: Context) {
  try {
    const { parts = [] } = await params;
    const auth = await authSettings();
    requireSameOrigin(request, auth);
    if (Number(request.headers.get("content-length")) > maxRequestBytes) {
      throw new ApiError("Choose images totaling up to 128 MB per upload.", 413);
    }
    const { backend } = await projectSettings();
    const { request: api } = await authorizedBackend(backend, auth);
    if (parts.length) {
      const [id, action] = parts;
      if (parts.length === 1 && id === "language-presets") {
        const response = await api("/language-presets", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: await request.text(),
        });
        return Response.json(await response.json(), { headers: privateHeaders });
      }
      if (parts.length === 1 && id === "check-uploads") {
        const response = await api("/uploads/check", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: await request.text(),
        });
        return Response.json(await response.json(), { headers: privateHeaders });
      }
      if (parts.length === 3 && action === "review" && /^[a-f0-9]{32}$/.test(id) && /^\d+$/.test(parts[2])) {
        const body = await request.json().catch(() => null);
        if (!["approve", "reject"].includes(body?.decision)) throw new ApiError("Invalid review decision.", 400);
        const response = await api(`/batches/${id}/images/${parts[2]}/review`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision: body.decision, note: body.note }),
        });
        return Response.json(publicBatch(await response.json()), { headers: privateHeaders });
      }
      if (parts.length !== 2 || !/^[a-f0-9]{32}$/.test(id) || !["cancel", "retry", "resume"].includes(action)) {
        throw new ApiError("Route not found.", 404);
      }
      const response = await api(`/batches/${id}/${action}`, { method: "POST" });
      return Response.json(publicBatch(await response.json()), { headers: privateHeaders });
    }
    const contentType = request.headers.get("content-type") ?? "";
    if (!request.body || !/^multipart\/form-data\s*;/i.test(contentType)) throw new ApiError("Choose image files to upload.", 400);
    const headers = new Headers({ "Content-Type": contentType });
    if (request.headers.get("X-Resume-Folder") === "1") headers.set("X-Resume-Folder", "1");
    const length = request.headers.get("content-length");
    if (length !== null) headers.set("Content-Length", length);
    const submission = {
      method: "POST",
      headers,
      body: request.body,
      duplex: "half" as const,
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(120000)]),
    };
    const response = await api("/batches/upload", submission);
    return Response.json(publicBatch(await response.json()), { status: 202, headers: privateHeaders });
  } catch (error) {
    return reply(error);
  }
}
