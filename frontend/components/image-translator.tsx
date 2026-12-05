"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ClipboardPaste, CloudUpload, FileImage, FolderOpen, Languages, LoaderCircle, LogOut, X } from "lucide-react";
import { BatchHistory } from "@/components/batch-history";
import { WorkspaceTools } from "@/components/workspace-tools";
import { BatchResults } from "@/components/batch-results";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { getJson, isUploadImage, languageLabel, languages, maxUploadBytes, queueLabel, translationApi, TranslationRequestError, type Batch, type BatchProgress } from "@/lib/translation";
import { clipboardImages, droppedImages, selectedImages, uploadKey, uploadSize, type UploadImage, type UploadSource } from "@/lib/upload";

const batchStorageKey = "image-translate.batch";
const batchUnavailableMessage = "This batch is no longer available. Upload the images again to start a new batch.";

function isBatchUnavailable(error: unknown) {
  return error instanceof TranslationRequestError && (error.status === 404 || error.status === 410);
}

function rememberBatch(id?: string) {
  try {
    if (id) sessionStorage.setItem(batchStorageKey, id);
    else sessionStorage.removeItem(batchStorageKey);
  } catch {
    // Translation still works when the browser restricts storage.
  }
}

function LanguageField({ source, value, onChange, disabled }: {
  source?: boolean; value: string; onChange: (value: string) => void; disabled: boolean;
}) {
  const id = source ? "source-language" : "target-language";
  const label = languageLabel(value);
  return (
    <div className="grid gap-2">
      <Label htmlFor={id}>{source ? "Source language" : "Target language"}</Label>
      <Select value={value} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger id={id} className="language-trigger h-11! w-full"><SelectValue>{label}</SelectValue></SelectTrigger>
        <SelectContent>
          {source && <SelectItem value="auto">Detect language</SelectItem>}
          {languages.map(([code, label]) => <SelectItem key={code} value={code}>{label}</SelectItem>)}
        </SelectContent>
      </Select>
    </div>
  );
}

type Account = { email?: string; role?: "admin" | "member"; busy: boolean; error: string; onSignOut: () => void };

export function ImageTranslator({ account }: { account?: Account }) {
  const [source, setSource] = useState("auto");
  const [target, setTarget] = useState("en");
  const [files, setFiles] = useState<UploadImage[]>([]);
  const [maxFiles, setMaxFiles] = useState(100);
  const [quotaRemaining, setQuotaRemaining] = useState<number | null>(null);
  const [settingsVersion, setSettingsVersion] = useState(0);
  const [connection, setConnection] = useState<"checking" | "online" | "offline">("checking");
  const [connectionAttempt, setConnectionAttempt] = useState(0);
  const [disconnectedBatch, setDisconnectedBatch] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [reading, setReading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [historyBatch, setHistoryBatch] = useState<Batch | null>(null);
  const [restoring, setRestoring] = useState(true);
  const [restoreFailed, setRestoreFailed] = useState(false);
  const [message, setMessage] = useState("");
  const [jobUpdate, setJobUpdate] = useState(false);
  const [uploadNotice, setUploadNotice] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const resumeInput = useRef<HTMLInputElement>(null);
  const [previousUploads, setPreviousUploads] = useState<string[]>([]);
  const [resumeSelection, setResumeSelection] = useState(false);
  const readingRef = useRef(false);
  const resultsHeading = useRef<HTMLHeadingElement>(null);
  const userStarted = useRef(false);
  const busy = submitting || Boolean(batch?.poll);
  const uploadDisabled = busy || reading || restoring;
  const excess = quotaRemaining === null ? 0 : Math.max(0, files.length - quotaRemaining);

  useEffect(() => {
    if (userStarted.current) return;
    const linkedId = new URL(window.location.href).searchParams.get("batch");
    let id = linkedId;
    try {
      id ??= sessionStorage.getItem(batchStorageKey);
    } catch {
      // The latest local batch is still available when storage is restricted.
    }
    const controller = new AbortController();
    const options = { signal: controller.signal };
    async function loadBatch() {
      const saved = id && /^[a-f0-9]{32}$/.test(id)
        ? await getJson<Batch>(translationApi + "/" + id, options).catch((error: unknown) => {
          if (!isBatchUnavailable(error)) throw error;
          if (!controller.signal.aborted) {
            rememberBatch();
            setMessage(batchUnavailableMessage);
          }
          return null;
        })
        : null;
      if (saved || linkedId || controller.signal.aborted) return saved;
      const latest = await getJson<{ batch: Batch | null }>(translationApi + "/latest", options);
      return latest.batch;
    }
    void loadBatch().then((saved) => {
      if (!controller.signal.aborted) setRestoreFailed(false);
      if (saved && !controller.signal.aborted && !userStarted.current) {
        setBatch(saved);
        setSource(saved.source_language);
        setTarget(saved.target_language);
        rememberBatch(saved.id);
      }
    }, () => { if (!controller.signal.aborted) setRestoreFailed(true); }).finally(() => {
      if (!controller.signal.aborted) setRestoring(false);
    });
    return () => controller.abort();
  }, [connectionAttempt]);

  useEffect(() => {
    const controller = new AbortController();
    void getJson<{ maxFiles: number; remainingImages?: number | null }>(translationApi, { signal: controller.signal }).then(
      (settings) => { if (!controller.signal.aborted) {
        setMaxFiles(settings.maxFiles); setQuotaRemaining(settings.remainingImages ?? null); setConnection("online");
      } },
      () => { if (!controller.signal.aborted) setConnection("offline"); },
    );
    return () => controller.abort();
  }, [connectionAttempt, settingsVersion]);

  useEffect(() => {
    const refresh = () => setSettingsVersion(value => value + 1);
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, []);

  function reconnect() {
    setConnection("checking");
    setConnectionAttempt(value => value + 1);
  }

  const batchId = batch?.id;
  const wasPolling = Boolean(batch?.poll);
  const reviewedCounts = batch?.images ? ["needs_review", "succeeded", "reused", "failed", "already_target", "cancelled", "removed"]
    .map(status => batch.images.filter(image => image.status === status).length).join(",") : "";
  const shouldPoll = !jobUpdate && Boolean(batch?.poll || batch?.queue);
  const reconnecting = Boolean(batchId && shouldPoll && disconnectedBatch === batchId);
  useEffect(() => {
    if (!batchId || !shouldPoll) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const url = translationApi + "/" + batchId;
        const options = { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) };
        const progress = await getJson<BatchProgress>(url + "/progress", options);
        if (controller.signal.aborted) return;
        const counts = progress.counts;
        const progressCounts = [counts.needs_review, counts.succeeded, counts.reused, counts.failed, counts.already_target,
          counts.cancelled ?? 0, counts.removed ?? 0].join(",");
        const refreshImages = progressCounts !== reviewedCounts || (!progress.poll && (wasPolling || !progress.queue));
        const details = refreshImages ? await getJson<Batch>(url, options) : null;
        if (controller.signal.aborted) return;
        setBatch((current) => current && current.id === batchId ? details ?? { ...current, ...progress } : current);
        setDisconnectedBatch(null);
        const next = details ?? progress;
        if (next.poll || next.queue) timer = setTimeout(refresh, next.poll ? 1600 : 5000);
      } catch (error) {
        if (controller.signal.aborted) return;
        if (isBatchUnavailable(error)) {
          rememberBatch();
          setBatch(null);
          setMessage(batchUnavailableMessage);
          return;
        }
        setDisconnectedBatch(batchId ?? null);
        timer = setTimeout(refresh, 3000);
      }
    }
    timer = setTimeout(refresh, 1200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [batchId, shouldPoll, wasPolling, reviewedCounts, connectionAttempt]);

  function openSavedBatch(saved: Batch) {
    setPreviousUploads([]);
    userStarted.current = true;
    if (batch && (batch.poll || batch.queue || historyBatch)) {
      setHistoryBatch(saved.id === batch.id ? null : saved);
      return;
    }
    setHistoryBatch(null);
    setBatch(saved);
    setSource(saved.source_language);
    setTarget(saved.target_language);
    setMessage("");
    setUploadNotice("");
    rememberBatch(saved.id);
  }

  const selectedBytes = files.reduce((bytes, entry) => bytes + entry.file.size, 0);
  async function resumeFolder(entries: UploadImage[]) {
    if (uploadDisabled || readingRef.current || files.length) return;
    readingRef.current = true;
    setReading(true);
    setMessage("");
    setUploadNotice("");
    setPreviousUploads([]);
    const selected: UploadImage[] = [];
    const submitted: string[] = [];
    let bytes = 0;
    let deferred = 0;
    try {
      const images = entries.filter(({ file }) => isUploadImage(file));
      if (!images.length) throw new Error("This folder contains no supported images.");
      for (let offset = 0; offset < images.length; offset += 100) {
        const group = images.slice(offset, offset + 100);
        const hashes: string[] = [];
        for (const { file } of group) {
          if (file.size > maxUploadBytes) throw new Error(file.name + " exceeds the upload limit.");
          const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
          hashes.push(Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join(""));
        }
        const known = await getJson<{ submitted: string[] }>(translationApi + "/check-uploads", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hashes, source_language: source, target_language: target }),
        });
        const matches = new Set(known.submitted);
        group.forEach((entry, i) => {
          if (matches.has(hashes[i])) submitted.push(entry.path);
          else if (selected.length < Math.min(maxFiles, quotaRemaining ?? maxFiles) && bytes + entry.file.size <= maxUploadBytes) {
            selected.push(entry);
            bytes += entry.file.size;
          } else deferred++;
        });
      }
      setPreviousUploads(submitted);
      setUploadNotice(`${selected.length} missing images selected. ${deferred} left for a later batch.`);
      if (selected.length) {
        setResumeSelection(true);
        userStarted.current = true;
        setHistoryBatch(null);
        setBatch(null);
        setFiles(selected);
        rememberBatch();
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not check the folder. Select it again to retry.");
    } finally {
      readingRef.current = false;
      setReading(false);
    }
  }
  const addImages = useCallback(async (selection: UploadSource, emptyMessage = "No supported images found. Choose JPG, JPEG, PNG, or WebP files.") => {
    if (uploadDisabled || readingRef.current) return;
    readingRef.current = true;
    setReading(true);
    setMessage("");
    setUploadNotice("");

    const next = new Map(files.map((entry) => [uploadKey(entry), entry]));
    if (!files.length) {
      setPreviousUploads([]);
      setResumeSelection(false);
    }
    let bytes = selectedBytes;
    let skipped = 0;
    let duplicates = 0;
    try {
      for await (const entry of selection) {
        if (!isUploadImage(entry.file)) {
          skipped++;
          continue;
        }
        const key = uploadKey(entry);
        if (next.has(key)) {
          duplicates++;
          continue;
        }
        next.set(key, entry);
        bytes += entry.file.size;
        if (next.size > maxFiles) throw new Error(`Up to ${maxFiles} images per batch. Choose fewer images or split the folder.`);
        if (bytes > maxUploadBytes) throw new Error("Up to 128 MB per batch. Choose fewer or smaller images.");
      }

      if (next.size > files.length) {
        userStarted.current = true;
        setRestoreFailed(false);
        rememberBatch();
        setBatch(null);
        setHistoryBatch(null);
        setFiles([...next.values()]);
      } else if (!duplicates) {
        setMessage(emptyMessage);
      }

      const notices = [];
      if (skipped && (next.size > files.length || duplicates)) {
        notices.push(`Skipped ${skipped} ${skipped === 1 ? "file" : "files"} with an unsupported format, an invalid name, or no content.`);
      }
      if (duplicates) notices.push(`${duplicates} ${duplicates === 1 ? "image was" : "images were"} already selected.`);
      setUploadNotice(notices.join(" "));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not read the selected images.");
    } finally {
      readingRef.current = false;
      setReading(false);
    }
  }, [files, maxFiles, selectedBytes, uploadDisabled]);

  useEffect(() => {
    function paste(event: ClipboardEvent) {
      if (uploadDisabled || event.defaultPrevented) return;
      if (event.target instanceof Element && event.target.closest("input, textarea, [contenteditable], [role='dialog']")) return;
      const files = event.clipboardData?.files;
      if (!files?.length) return;
      event.preventDefault();
      void addImages(selectedImages(files), "Copy a JPG, JPEG, PNG, or WebP image, then paste it here.");
    }
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  }, [addImages, uploadDisabled]);

  async function translate() {
    if (uploadDisabled || readingRef.current || excess > 0) return;
    if (!files.length) {
      input.current?.click();
      return;
    }
    if (source === target) {
      setMessage("Choose a different target language.");
      return;
    }
    setSubmitting(true);
    setMessage("");
    setUploadNotice("");
    try {
      const step = resumeSelection ? 10 : files.length;
      for (let offset = 0; offset < files.length; offset += step) {
        const form = new FormData();
        files.slice(offset, offset + step).forEach(({ file }) => form.append("files", file));
        form.set("source_language", source);
        form.set("target_language", target);
        const submitted = await getJson<Batch>(translationApi, {
          method: "POST", body: form, headers: resumeSelection ? { "X-Resume-Folder": "1" } : undefined,
        });
        setBatch(submitted);
        rememberBatch(submitted.id);
        setFiles(files.slice(offset + step));
      }
      if (files.length > step) setUploadNotice("Folder submitted. Open History to review each batch.");
      setResumeSelection(false);
      setPreviousUploads([]);
    } catch (error) {
      const detail = error instanceof Error ? error.message : "The batch could not be started.";
      if (resumeSelection) {
        setFiles([]);
        setResumeSelection(false);
        setMessage(detail + " Choose Resume folder again to check which images were accepted.");
      } else setMessage(detail);
    } finally {
      setSubmitting(false);
      setSettingsVersion(value => value + 1);
    }
  }

  async function updateJob(action: "cancel" | "retry" | "resume") {
    if (!batch || jobUpdate) return;
    setJobUpdate(true);
    setMessage("");
    try {
      setBatch(await getJson<Batch>(`${translationApi}/${batch.id}/${action}`, { method: "POST" }));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not update the batch.");
    } finally {
      setJobUpdate(false);
    }
  }

  const total = batch?.total ?? files.length;
  const remaining = batch ? batch.counts.pending + batch.counts.running : files.length;
  const processed = total - remaining;
  const failed = batch?.counts.failed ?? 0;
  const paused = batch?.pause_reason ?? (remaining ? batch?.provider_pause?.pause_reason : null);
  const batchLabel = batch?.cancel_requested && batch.poll ? "Cancelling after current image"
    : batch?.queue ? queueLabel(batch.queue) : batch?.status === "running" ? "Processing image"
    : batch?.status === "queued" ? "Queued" : batch?.status.replaceAll("_", " ");
  const viewedBatch = historyBatch ?? batch;

  return (
    <main className="mx-auto flex min-h-svh w-full max-w-[796px] items-start px-3 py-5 sm:px-6 sm:py-12">
      <Card className="translation-panel w-full gap-0 overflow-hidden rounded-2xl border p-0">
        <header className="flex items-center justify-between gap-3 border-b px-4 py-4 sm:px-5">
          <div className="flex items-center gap-2.5">
            <Languages className="brand-icon size-[21px] shrink-0" aria-hidden="true" />
            <h1 className="text-[17px] font-semibold tracking-tight">Image Translate</h1>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <BatchHistory selectedId={viewedBatch?.id} onSelect={openSavedBatch} onShowResults={() => resultsHeading.current?.focus()}
              blocked={submitting ? "Wait for the upload to finish."
                : reading ? "Wait for the images to finish loading."
                  : files.length ? "Translate or clear your selected images before opening a saved batch." : null} />
            <button type="button" onClick={reconnect}
              className="connection flex min-h-7 items-center gap-1.5 rounded-md px-2 text-xs"
              title="Check the translation backend">
              <span className={"connection-dot " + (reconnecting ? "offline" : connection)} aria-hidden="true" />
              {reconnecting ? "Reconnecting" : connection === "checking" ? "Checking" : connection === "online" ? "Backend online" : "Backend offline"}
            </button>
            <ThemeToggle />
            {account && <Button type="button" variant="ghost" size="icon" disabled={account.busy} onClick={account.onSignOut}
              aria-label="Sign out" title={account.email ? "Sign out of " + account.email : "Sign out"}>
              <LogOut aria-hidden="true" />
            </Button>}
          </div>
        </header>

        <div className="space-y-3 px-4 py-5 sm:px-5">
          {account?.role === "admin" && <Button asChild variant="outline"><Link href="/admin">Admin Dashboard</Link></Button>}
          {account?.error && <p role="alert" className="text-sm text-destructive">{account.error}</p>}
          <div className="grid gap-3 sm:grid-cols-2">
            <LanguageField source value={source} onChange={setSource} disabled={busy || reading || (resumeSelection && !!files.length)} />
            <LanguageField value={target} onChange={setTarget} disabled={busy || reading || (resumeSelection && !!files.length)} />
          </div>

          <WorkspaceTools source={source} target={target} version={settingsVersion}
            disabled={busy || reading || restoring || (resumeSelection && !!files.length)}
            apply={pair => { setSource(pair.source); setTarget(pair.target); }}
            onUpdate={updated => {
              setBatch(current => current?.id === updated.id ? updated : current);
              setHistoryBatch(current => current?.id === updated.id ? updated : current);
            }} />
          <input ref={input} type="file" accept=".jpg,.jpeg,.png,.webp" className="sr-only"
            tabIndex={-1} multiple disabled={uploadDisabled} aria-label="Image files"
            onChange={(event) => {
              if (event.target.files?.length) void addImages(selectedImages(event.target.files));
              event.target.value = "";
            }} />
          <input ref={resumeInput} type="file" webkitdirectory="" hidden multiple aria-label="Resume image folder"
            onChange={(event) => {
              if (event.target.files) void resumeFolder(selectedImages(event.target.files));
              event.target.value = "";
            }} />
          <input ref={folderInput} type="file" webkitdirectory="" className="sr-only"
            tabIndex={-1} multiple disabled={uploadDisabled} aria-label="Image folder"
            onChange={(event) => {
              if (event.target.files) void addImages(selectedImages(event.target.files));
              event.target.value = "";
            }} />
          <div className={"drop-zone flex min-h-[156px] flex-col items-center justify-center gap-2 rounded-xl px-3 py-5 text-center " + (dragging ? "is-dragging" : "")}
            onDragOver={(event) => {
              if (!event.dataTransfer.types.includes("Files")) return;
              event.preventDefault();
              event.dataTransfer.dropEffect = uploadDisabled ? "none" : "copy";
              if (!uploadDisabled) setDragging(true);
            }}
            onDragLeave={(event) => {
              if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              if (!uploadDisabled && !readingRef.current) void addImages(droppedImages(event.dataTransfer));
            }}>
            <CloudUpload className="brand-icon size-8" aria-hidden="true" />
            <p className="text-sm font-semibold">Drop images or folders here</p>
            <div className="my-1 flex flex-wrap justify-center gap-2">
              <Button type="button" variant="outline" size="lg" disabled={uploadDisabled} onClick={() => input.current?.click()}>
                <FileImage aria-hidden="true" /> Choose images
              </Button>
              <Button type="button" variant="outline" size="lg" disabled={uploadDisabled} onClick={() => folderInput.current?.click()}>
                <FolderOpen aria-hidden="true" /> Choose folder
              </Button>
              <Button type="button" variant="outline" size="lg" disabled={uploadDisabled || files.length > 0}
                onClick={() => resumeInput.current?.click()}>Resume folder</Button>
              <Button type="button" variant="outline" size="lg" disabled={uploadDisabled}
                onClick={() => void addImages(clipboardImages(), "Copy an image or screenshot, then paste it here.")}>
                <ClipboardPaste aria-hidden="true" /> Paste images
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">JPG, JPEG, PNG, WebP · Up to {maxFiles} images · 128 MB total</p>
          </div>

          {uploadNotice && <p role="status" className="text-sm text-muted-foreground">{uploadNotice}</p>}
          {previousUploads.length > 0 && <details className="text-sm">
            <summary>{previousUploads.length} previously submitted {previousUploads.length === 1 ? "image" : "images"}</summary>
            <ul className="max-h-32 overflow-auto">{previousUploads.map(path => <li key={path}>{path}</li>)}</ul>
          </details>}
          {quotaRemaining !== null && <p className="text-sm text-muted-foreground">
            {quotaRemaining} {quotaRemaining === 1 ? "image" : "images"} remaining this month.
          </p>}
          {excess > 0 && <p role="alert" className="text-sm text-destructive">
            Remove {excess} {excess === 1 ? "image" : "images"} to fit your remaining allowance.
          </p>}

          {files.length > 0 && (
            <div className="overflow-hidden rounded-lg border">
              <div className="flex flex-wrap items-center justify-between gap-1 border-b px-3 py-1.5">
                <span className="text-xs text-muted-foreground" role="status">{files.length} / {maxFiles} selected · {uploadSize(selectedBytes)} / 128 MB</span>
                <Button type="button" variant="ghost" size="sm" disabled={uploadDisabled}
                  onClick={() => { setFiles([]); setMessage(""); setUploadNotice(""); setPreviousUploads([]); setResumeSelection(false); }}>Clear selection</Button>
              </div>
              <ul className="max-h-36 divide-y overflow-y-auto" aria-label="Selected images">
                {files.map((entry) => (
                  <li key={uploadKey(entry)} className="flex items-center gap-2 px-3 py-1.5">
                    <FileImage className="brand-icon size-4 shrink-0" aria-hidden="true" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm" title={entry.file.name}>{entry.file.name}</span>
                      {entry.path !== entry.file.name && (
                        <span className="block truncate text-xs text-muted-foreground" title={entry.path}>{entry.path}</span>
                      )}
                    </span>
                    <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{uploadSize(entry.file.size)}</span>
                    <Button type="button" variant="ghost" size="icon-sm" disabled={uploadDisabled} aria-label={"Remove " + entry.path}
                      onClick={() => setFiles((selected) => selected.filter((file) => uploadKey(file) !== uploadKey(entry)))}>
                      <X aria-hidden="true" />
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <Button className="translate-button h-12 w-full rounded-lg font-semibold" type="button" disabled={uploadDisabled || excess > 0}
            onClick={() => void translate()}>
            {(busy || reading) && <LoaderCircle className="animate-spin" aria-hidden="true" />}
              {submitting ? "Submitting images…" : reconnecting ? "Reconnecting…" : busy ? batchLabel : reading ? "Reading images…" : "Translate Images"}
          </Button>
          {(connection === "offline" || reconnecting || restoreFailed) && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span>Connection unavailable. Reconnect to check your batch, or reopen it from History later.</span>
              <Button variant="outline" size="sm" onClick={reconnect}>Reconnect</Button>
            </div>
          )}
          {message && <p role="alert" className="text-sm text-destructive">{message}</p>}
        </div>

        <section aria-labelledby="progress-heading" className="border-t px-4 py-5 sm:px-5">
            {reconnecting && <p role="status" className="mb-3 text-sm">Connection lost. Reconnecting to your batch…</p>}
          <div className="mb-3 flex justify-between gap-2 text-sm">
            <h2 id="progress-heading" ref={resultsHeading} tabIndex={-1} className="scroll-mt-5 font-semibold">Batch progress</h2>
            <span className="tabular-nums">{restoring && !batch && !files.length ? "Loading results…" : processed + " / " + total}</span>
          </div>
          <Progress aria-label="Batch progress" value={total ? (processed / total) * 100 : 0} className="batch-progress h-2" />
          <dl className="mt-3 grid grid-cols-3 gap-2" aria-live="polite">
            <div><dt className="text-xs text-muted-foreground">Processed</dt><dd className="mt-1.5 text-lg font-semibold tabular-nums">{processed}</dd></div>
            <div><dt className="text-xs text-muted-foreground">Pending</dt><dd className="mt-1.5 text-lg font-semibold tabular-nums">{remaining}</dd></div>
            <div><dt className="text-xs text-muted-foreground">Failed</dt><dd className={"mt-1.5 text-lg font-semibold tabular-nums " + (failed ? "text-destructive" : "text-emerald-700 dark:text-emerald-400")}>{failed}</dd></div>
          </dl>
          {paused && <p role="status" className="mt-3 text-sm text-amber-800 dark:text-amber-300">{paused}</p>}
          {batch?.poll && !paused && !reconnecting && !batch.cancel_requested && <p className="mt-2 text-sm text-muted-foreground">
            {batch.estimated_seconds
              ? "Estimated time remaining: " + batch.estimated_seconds.map(seconds =>
                seconds < 60 ? seconds + " sec" : Math.ceil(seconds / 60) + " min").join(" – ")
              : "Estimating time after the first image finishes."}
          </p>}
          {batch && <div className="mt-3 flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-muted-foreground capitalize">
              {batchLabel}
            </span>
            {Boolean(batch.counts.cancelled) && <span className="text-xs text-muted-foreground">{batch.counts.cancelled} cancelled</span>}
            {!batch.cancel_requested && !(batch.status === "paused" && batch.provider_pause) && ["queued", "running", "paused"].includes(batch.status) &&
              <Button variant="outline" size="sm" disabled={jobUpdate} onClick={() => void updateJob("cancel")}>Cancel batch</Button>}
            {!batch.poll && !batch.artifacts_expired_at && (batch.counts.failed > 0 || Boolean(batch.counts.cancelled)) &&
              ["failed", "completed_with_errors", "needs_review", "cancelled"].includes(batch.status) &&
              <Button variant="outline" size="sm" disabled={jobUpdate} onClick={() => void updateJob("retry")}>Retry remaining images</Button>}
            {batch.status === "paused" && <Button variant="outline" size="sm" disabled={jobUpdate} onClick={() => void updateJob("resume")}>Resume batch</Button>}
          </div>}
          {batch?.artifacts_expired_at && <p className="mt-2 text-sm text-muted-foreground">Saved images expired. Batch history and the CSV report are still available.</p>}
        </section>

        {historyBatch && <div className="flex flex-wrap items-center justify-between gap-2 border-t px-5 py-3">
          <span>Saved batch · {historyBatch.images[0]?.filename ?? historyBatch.id.slice(0, 8)}</span>
          <Button variant="outline" size="sm" onClick={() => setHistoryBatch(null)}>Back to active batch</Button>
        </div>}
        {viewedBatch && (!viewedBatch.poll || viewedBatch.images.some(image => image.output_path || image.status === "failed")) &&
          <BatchResults key={viewedBatch.id} batch={viewedBatch} onUpdate={(updated) => {
            const update = (current: Batch | null) => current?.id === updated.id ? updated : current;
            setHistoryBatch(update);
            setBatch(update);
          }} />}
      </Card>
    </main>
  );
}
