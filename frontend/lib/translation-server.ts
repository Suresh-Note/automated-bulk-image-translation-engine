import { createReadStream } from "node:fs";
import { lstat, readFile, realpath } from "node:fs/promises";
import path from "node:path";
import { Readable } from "node:stream";
import { parseEnv } from "node:util";
import type { Batch, BatchProgress } from "./translation";

export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

export async function projectEnvironment() {
  if (process.env.BACKEND_URL && process.env.APP_ORIGIN) {
    return { root: "/", read: (key: string) => process.env[key] };
  }
  const root = path.resolve(process.cwd(), "..");
  const settings: NodeJS.Dict<string> = await readFile(path.join(root, ".env"), "utf8")
    .then(parseEnv)
    .catch((error: NodeJS.ErrnoException) => {
      if (error.code === "ENOENT") return {};
      throw error;
    });
  return { root, read: (key: string) => process.env[key] ?? settings[key] };
}

export async function projectSettings() {
  const { root, read } = await projectEnvironment();
  const backendUrl = read("BACKEND_URL");
  let backend: string;
  if (backendUrl) {
    const url = URL.parse(backendUrl);
    if (!url || !["http:", "https:"].includes(url.protocol) || url.pathname !== "/" ||
        url.username || url.password || url.search || url.hash) {
      throw new ApiError("Set BACKEND_URL to the translation backend's HTTP or HTTPS origin.", 500);
    }
    backend = url.origin;
  } else {
    const port = Number(read("BACKEND_PORT") ?? 8000);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new ApiError("Check BACKEND_PORT in the project .env file.", 500);
    }
    backend = "http://127.0.0.1:" + port;
  }
  return {
    backend,
    data: path.resolve(/* turbopackIgnore: true */ root, read("DATA_DIR") ?? "data"),
  };
}

export async function backendRequest(backend: string, endpoint: string, options?: RequestInit) {
  let response: Response;
  try {
    response = await fetch(backend + endpoint, {
      ...options,
      cache: "no-store",
      signal: options?.signal ?? AbortSignal.timeout(options?.method === "POST" ? 120000 : 10000),
    });
  } catch {
    throw new ApiError("The translation service is unavailable. Reconnect and try again.", 503);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      typeof body?.detail === "string" ? body.detail : "The translation backend could not complete this request.",
      response.status,
    );
  }
  return response;
}

export function publicProgress(batch: BatchProgress): BatchProgress {
  const { id, source_language, target_language, status, total, poll, counts, pause_reason, provider_pause, cancel_requested, artifacts_expired_at, queue } = batch;
  return {
    estimated_seconds: batch.estimated_seconds,
    id, source_language, target_language, status, total, poll, counts, pause_reason, provider_pause, cancel_requested, artifacts_expired_at, queue,
  };
}

export function publicBatch(batch: Batch): Batch {
  return {
    ...publicProgress(batch),
    images: batch.images.map(({ position, filename, status, error, output_path }) => ({
      position, filename, status, error, output_path: output_path ? "available" : null,
    })),
  };
}

export async function approvedImage(data: string, owner: string, batch: string, outputPath: string) {
  const expected = path.join(data, "output", owner, batch);
  const output = await realpath(expected);
  if (output !== expected) throw new ApiError("The output image is unavailable.", 404);
  const file = await realpath(path.resolve(data, outputPath));
  const relative = path.relative(output, file);
  if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) {
    throw new ApiError("The output image is unavailable.", 404);
  }
  const types: Record<string, string> = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
  };
  const type = types[path.extname(file).toLowerCase()];
  const info = await lstat(file);
  if (!type || !info.isFile()) throw new ApiError("The output image is unavailable.", 404);
  return new Response(Readable.toWeb(createReadStream(file)) as ReadableStream<Uint8Array>, {
    headers: { "Content-Type": type, "Content-Length": String(info.size), "Cache-Control": "no-store" },
  });
}
