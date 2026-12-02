export const translationApi = "/api/translate";
export const imageExtensions = /\.(jpe?g|png|webp)$/i;
export const maxUploadBytes = 128 * 1024 * 1024;

export function isUploadImage(file: File) {
  const name = file.name.includes("/") ? file.name.split("/").pop()! : file.name;
  return file.size > 0 && imageExtensions.test(name) && !/[<>:"/\\|?*\x00-\x1f]/.test(name)
    && !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\./i.test(name);
}

export class TranslationRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function getJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (response.status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new Event("image-translate:sign-in-required"));
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || !body) {
    throw new TranslationRequestError(body?.detail ?? "The request did not finish. Please try again.", response.status);
  }
  return body;
}

export type TranslationImage = {
  position: number;
  filename: string;
  status: string;
  error?: string | null;
  output_path?: string | null;
};

export type QueueStatus = {
  state: "processing" | "waiting" | "retry_wait" | "paused" | "provider_paused" | "member_disabled";
  position: number | null;
};

export function queueLabel(queue: QueueStatus) {
  switch (queue.state) {
    case "processing": return "Processing image";
    case "waiting": return queue.position === null ? "Queued" : `Queued · position ${queue.position}`;
    case "retry_wait": return "Waiting for retry";
    case "paused": return "Paused";
    case "provider_paused": return "Waiting for provider pause to clear";
    case "member_disabled": return "Member access disabled";
  }
}

export type BatchProgress = {
  estimated_seconds?: [number, number] | null;
  id: string;
  source_language: string;
  target_language: string;
  status: string;
  total: number;
  poll: boolean;
  counts: {
    pending: number;
    running: number;
    needs_review: number;
    succeeded: number;
    reused: number;
    failed: number;
    already_target: number;
    cancelled?: number;
    removed?: number;
  };
  pause_reason?: string | null;
  provider_pause?: { pause_reason: string } | null;
  cancel_requested?: boolean;
  artifacts_expired_at?: number | null;
  queue?: QueueStatus | null;
};

export type Batch = BatchProgress & { images: TranslationImage[] };

export type BatchSummary = Pick<Batch, "id" | "source_language" | "target_language" | "status" | "total"> & {
  created_at: number;
  first_filename: string | null;
};

export type HistoryPage = {
  batches: BatchSummary[];
  next: string | null;
};

export const languages = [
  ["ar", "Arabic"], ["bn", "Bengali"], ["zh-CN", "Chinese (Simplified)"],
  ["zh-TW", "Chinese (Traditional)"], ["nl", "Dutch"], ["en", "English"],
  ["fr", "French"], ["de", "German"], ["gu", "Gujarati"], ["hi", "Hindi"],
  ["id", "Indonesian"], ["it", "Italian"], ["ja", "Japanese"], ["kn", "Kannada"],
  ["ko", "Korean"], ["ml", "Malayalam"], ["mr", "Marathi"], ["pl", "Polish"],
  ["pt", "Portuguese"], ["pa", "Punjabi"], ["ru", "Russian"], ["es", "Spanish"],
  ["ta", "Tamil"], ["te", "Telugu"], ["th", "Thai"], ["tr", "Turkish"],
  ["uk", "Ukrainian"], ["ur", "Urdu"], ["vi", "Vietnamese"],
] as const;

export function languageLabel(code: string) {
  return code === "auto" ? "Detect language" : languages.find(([value]) => value === code)?.[1] ?? code;
}
