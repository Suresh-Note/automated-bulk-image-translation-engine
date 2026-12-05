"use client";

import { useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { ChevronLeft, ChevronRight, Download, LoaderCircle, Maximize, Minimize, Search, Trash2, X } from "lucide-react";
import { Dialog } from "radix-ui";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { getJson, imageExtensions, translationApi, type Batch } from "@/lib/translation";

function downloadFile(url: string, filename: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
}

async function downloadPng(url: string, filename: string) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("The translated image could not be downloaded.");
  let blob = await response.blob();
  if (blob.type !== "image/png") {
    const bitmap = await createImageBitmap(blob);
    try {
      const canvas = document.createElement("canvas");
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      canvas.getContext("2d")?.drawImage(bitmap, 0, 0);
      blob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob((png) => png ? resolve(png) : reject(new Error("Could not create the PNG.")));
      });
    } finally {
      bitmap.close();
    }
  }
  const objectUrl = URL.createObjectURL(blob);
  downloadFile(objectUrl, filename.replace(imageExtensions, ".png"));
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

const filters = [
  ["all", "All results"],
  ["translated", "Translated"],
  ["failed", "Failed"],
  ["cancelled", "Cancelled"],
  ["already_target", "Already in target language"],
] as const;

export function BatchResults({ batch, onUpdate, inbox }: {
  batch: Batch; onUpdate: (batch: Batch) => void; inbox?: { position: number; close: () => void };
}) {
  const [removing, setRemoving] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [position, setPosition] = useState<number | null>(inbox?.position ?? null);
  const [note, setNote] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [original, setOriginal] = useState(Boolean(inbox));
  const [zoom, setZoom] = useState(1);
  const panes = useRef<(HTMLDivElement | null)[]>([]);
  const [failedUrls, setFailedUrls] = useState<string[]>([]);
  const [downloadError, setDownloadError] = useState("");
  const [preparing, setPreparing] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const baseUrl = translationApi + "/" + batch.id;
  const translated = batch.images.filter((image) => image.output_path);
  const pendingReview = translated.filter((image) => image.status === "needs_review").length;
  const approved = translated.filter((image) => ["succeeded", "reused"].includes(image.status)).length;
  const visible = batch.images.filter((image) =>
    (filter === "all" || (filter === "translated" ? image.output_path : image.status === filter)) &&
    image.filename.toLowerCase().includes(query.trim().toLowerCase()) &&
    (image.output_path || ["failed", "cancelled", "already_target"].includes(image.status)),
  );
  const reviewImages = visible.filter((image) => image.output_path && (!inbox || image.position === inbox.position));
  const index = reviewImages.findIndex((image) => image.position === position);
  const preview = reviewImages[index];

  function openPreview(event: MouseEvent<HTMLButtonElement>, next: number) {
    trigger.current = event.currentTarget;
    setPosition(next);
    setNote("");
    setExpanded(false);
    setZoom(1);
    setOriginal(false);
    setFailedUrls([]);
    setDownloadError("");
  }

  function move(offset: number) {
    const next = reviewImages[index + offset];
    if (next) {
      setPosition(next.position);
      setNote("");
      setFailedUrls([]);
      setDownloadError("");
    }
  }

  function navigate(event: KeyboardEvent) {
    if (event.repeat || event.altKey || event.ctrlKey || event.metaKey || reviewing || removing || preparing) return;
    if (event.target instanceof HTMLSelectElement || event.target instanceof HTMLTextAreaElement) return;
    if (preview?.status === "needs_review" && ["a", "r"].includes(event.key.toLowerCase())) {
      event.preventDefault();
      void review(event.key.toLowerCase() === "a" ? "approve" : "reject");
      return;
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      move(event.key === "ArrowLeft" ? -1 : 1);
    }
  }

  async function saveImage(imagePosition: number, filename: string) {
    setDownloadError("");
    try {
      await downloadPng(baseUrl + "/image/" + imagePosition, filename);
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : "Could not download the PNG.");
    }
  }

  async function removeResult(imagePosition: number, filename: string) {
    if (!window.confirm(`Remove the translation of “${filename}” from this batch and future ZIP downloads? Your original image will be kept.`)) return;
    setRemoving(true);
    setDownloadError("");
    try {
      onUpdate(await getJson<Batch>(baseUrl + "/image/" + imagePosition, { method: "DELETE" }));
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : "Could not remove the translation.");
    } finally {
      setRemoving(false);
    }
  }

  async function review(decision: "approve" | "reject") {
    if (!preview || reviewing) return;
    setReviewing(true);
    setDownloadError("");
    try {
      const updated = await getJson<Batch>(baseUrl + "/review/" + preview.position, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, note: decision === "reject" && note.trim() ? note.trim() : undefined }),
      });
      onUpdate(updated);
      setNote("");
      const next = [...reviewImages.slice(index + 1), ...reviewImages.slice(0, index)]
        .find(image => updated.images.some(row => row.position === image.position && row.status === "needs_review"));
      setPosition(next?.position ?? null);
      setFailedUrls([]);
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : "Could not save the review.");
    } finally {
      setReviewing(false);
    }
  }

  async function saveAll(approvedOnly = false) {
    setPreparing(true);
    setDownloadError("");
    try {
      const archive = baseUrl + "/archive?approved=" + (approvedOnly ? "1" : "0");
      const response = await fetch(archive + "&prepare=1");
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(error?.detail ?? "Could not prepare the ZIP. Try again.");
      }
      // Let the browser stream the archive to disk.
      downloadFile(archive, (approvedOnly ? "approved-" : "translated-") + batch.id + ".zip");
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : "Could not download the ZIP.");
    } finally {
      setPreparing(false);
    }
  }

  return (
    <>
      {!inbox && <section aria-labelledby="results-heading" className="space-y-3 border-t px-4 py-5 sm:px-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="results-heading" className="text-sm font-semibold">Results</h2>
          <p className="mt-1 text-xs text-muted-foreground">{pendingReview} ready for review · {approved} approved</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!batch.poll && <Button asChild variant="outline" size="sm">
            <a href={baseUrl + "/report"}><Download aria-hidden="true" />CSV report</a>
          </Button>}
          {approved > 0 && !batch.poll && (
            <Button size="sm" variant="outline" disabled={preparing || removing || reviewing || batch.counts.running > 0}
              onClick={() => void saveAll(true)}><Download aria-hidden="true" />Download approved PNGs</Button>
          )}
          {translated.length > 0 && !batch.poll && (
            <Button size="sm" type="button" disabled={preparing || removing || batch.counts.running > 0}
              onClick={() => void saveAll()}>
              {preparing ? <LoaderCircle className="animate-spin" aria-hidden="true" /> : <Download aria-hidden="true" />}
              {preparing ? "Preparing ZIP…" : "Download all PNGs"}
            </Button>
          )}
        </div>
      </div>
      {downloadError && !preview && <p role="alert" className="text-sm text-destructive">{downloadError}</p>}
      {batch.total > 1 && (
        <div className="flex flex-col gap-2 sm:flex-row">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-muted-foreground" aria-hidden="true" />
            <input type="search" aria-label="Search results by filename" placeholder="Search filenames"
              className="h-9 w-full rounded-lg border bg-background pr-3 pl-8 text-sm placeholder:text-muted-foreground"
              value={query} onChange={(event) => setQuery(event.target.value)} />
          </div>
          <Select value={filter} onValueChange={setFilter}>
            <SelectTrigger aria-label="Filter results" className="h-9! w-full sm:w-auto">
              <SelectValue>{filters.find(([value]) => value === filter)?.[1]}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              {filters.map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
      )}

      {visible.length === 0 && <p className="text-sm text-muted-foreground">No images match this view.</p>}
      <ul className="grid gap-2 sm:grid-cols-2">
        {visible.map((image) => {
          if (!image.output_path) {
            return (
              <li key={image.position} className="rounded-lg border p-2.5 text-sm">
                <p className="break-all font-medium">{image.filename}</p>
                <p className={"text-xs " + (image.status === "failed" ? "text-destructive" : "text-muted-foreground")}>
                  {image.status === "failed" ? (image.error ?? "Translation failed.")
                    : image.status === "cancelled" ? "Cancelled" : "Already in the target language"}
                </p>
              </li>
            );
          }
          return (
            <li key={image.position} className="flex items-center gap-2 rounded-lg border pr-2">
              <button type="button" className="result-preview flex min-w-0 flex-1 items-center gap-2.5 rounded-lg p-2 text-left"
                aria-label={"Review " + image.filename} onClick={(event) => openPreview(event, image.position)}>
                <span className="result-thumbnail">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={baseUrl + "/image/" + image.position} alt="" loading="lazy" className="size-full rounded object-contain" />
                </span>
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium" title={image.filename}>{image.filename}</span>
                  <span className="block text-xs text-muted-foreground">{image.status === "needs_review" ? "Ready for review" : "Approved"}</span>
                </span>
              </button>
              <Button variant="ghost" size="icon-sm" aria-label={"Download " + image.filename + " as PNG"}
                title="Download PNG" onClick={() => void saveImage(image.position, image.filename)}>
                <Download aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="icon-sm" disabled={removing || preparing}
                aria-label={"Remove translation of " + image.filename} title="Remove translation"
                onClick={() => void removeResult(image.position, image.filename)}>
                <Trash2 aria-hidden="true" />
              </Button>
            </li>
          );
        })}
      </ul>

      </section>}
      <Dialog.Root open={Boolean(preview)} onOpenChange={(open) => { if (!open) { setPosition(null); inbox?.close(); } }}>
        <Dialog.Portal>
          <Dialog.Overlay className="review-overlay" />
          <Dialog.Content className={"review-dialog " + (expanded ? "is-expanded" : "")}
            onKeyDown={navigate} onCloseAutoFocus={(event) => { if (trigger.current) { event.preventDefault(); trigger.current.focus(); } }}>
            <header className="flex items-start justify-between gap-2 border-b px-3 py-2.5 sm:px-4">
              <div className="min-w-0">
                <Dialog.Title className="truncate text-sm font-semibold">{preview?.filename}</Dialog.Title>
                <Dialog.Description className="mt-0.5 text-xs text-muted-foreground">
                  {index + 1} of {reviewImages.length} · A approve · R reject · ← → navigate
                </Dialog.Description>
              </div>
              <div className="flex shrink-0 gap-1">
                <Button variant="ghost" size="icon" aria-label={expanded ? "Restore preview size" : "Maximize preview"}
                  title={expanded ? "Restore size" : "Maximize preview"} onClick={() => setExpanded(!expanded)}>
                  {expanded ? <Minimize aria-hidden="true" /> : <Maximize aria-hidden="true" />}
                </Button>
                <Dialog.Close asChild>
                  <Button variant="ghost" size="icon" aria-label="Close preview" title="Close preview"><X aria-hidden="true" /></Button>
                </Dialog.Close>
              </div>
            </header>
            <div className="review-image-area" style={{ gridTemplateColumns: original ? "1fr 1fr" : "1fr" }}>
              {preview && (original ? ["Original", "Translation"] : ["Translation"]).map((label, i) => {
                const url = baseUrl + (label === "Original" ? "/original/" : "/image/") + preview.position;
                return <div key={label} className="flex h-full min-h-0 w-full min-w-0 flex-col">
                  <span className="text-center text-xs">{label}</span>
                  <div key={preview.position} ref={node => { panes.current[i] = node; }} className="min-h-0 flex-1 overflow-auto"
                    onScroll={event => {
                      const other = panes.current[1 - i];
                      if (original && other) {
                        other.scrollTop = event.currentTarget.scrollTop;
                        other.scrollLeft = event.currentTarget.scrollLeft;
                      }
                    }}>
                    {failedUrls.includes(url) ? <p>This image could not be loaded.</p> :
                      <div style={{ width: zoom * 100 + "%", height: zoom * 100 + "%" }}>
                        {/* eslint-disable-next-line @next/next/no-img-element */}
                        <img src={url} alt={label + " " + preview.filename} onError={() => setFailedUrls(urls => [...urls, url])} />
                      </div>}
                  </div>
                </div>;
              })}
            </div>
            <footer className="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2.5 sm:px-4">
              {preview?.status === "needs_review" && <textarea aria-label="Rejection note" placeholder="Reason for rejection (optional)"
                className="w-full rounded-md border bg-background px-2 py-1 text-sm" rows={1} maxLength={500}
                value={note} disabled={reviewing} onChange={event => setNote(event.target.value)} />}
              <div className="flex gap-1.5">
                <Button variant="outline" size="sm" disabled={index <= 0} onClick={() => move(-1)}>
                  <ChevronLeft aria-hidden="true" />Previous
                </Button>
                <Button variant="outline" size="sm" disabled={index >= reviewImages.length - 1} onClick={() => move(1)}>
                  Next<ChevronRight aria-hidden="true" />
                </Button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <select aria-label="Review zoom" value={zoom} onChange={event => setZoom(Number(event.target.value))}>
                  {[1, 2, 3, 4].map(value => <option key={value} value={value}>{value * 100}%</option>)}
                </select>
                <Button variant="outline" size="sm" onClick={() => { setOriginal(!original); setFailedUrls([]); }}>
                  {original ? "Show translation" : "Compare original"}
                </Button>
                {preview?.status === "needs_review" && <>
                  <Button size="sm" disabled={reviewing || removing || preparing} onClick={() => void review("approve")}>Approve</Button>
                  <Button variant="outline" size="sm" disabled={reviewing || removing || preparing} onClick={() => void review("reject")}>Reject</Button>
                </>}
                {preview && <Button size="sm" onClick={() => void saveImage(preview.position, preview.filename)}>
                  <Download aria-hidden="true" />PNG
                </Button>}
              </div>
              {downloadError && <p role="alert" className="w-full text-xs text-destructive">{downloadError}</p>}
            </footer>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}
