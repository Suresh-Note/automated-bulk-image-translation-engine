"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowRight, ChevronRight, History, LoaderCircle, X } from "lucide-react";
import { Dialog } from "radix-ui";
import { Button } from "@/components/ui/button";
import { getJson, languageLabel, translationApi, type Batch, type HistoryPage } from "@/lib/translation";

const statusLabels: Record<string, string> = {
  queued: "Queued",
  running: "Translating",
  needs_review: "Ready for review",
  completed: "Completed",
  completed_with_errors: "Completed with errors",
  failed: "Failed",
  paused: "Paused",
  cancelled: "Cancelled",
  already_target: "Already in target language",
};

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

type HistoryProps = {
  selectedId?: string;
  blocked: string | null;
  onSelect: (batch: Batch) => void;
};

function HistoryList({ selectedId, blocked, onSelect }: HistoryProps) {
  const [page, setPage] = useState<HistoryPage | null>(null);
  const [text, setText] = useState("");
  const [request, setRequest] = useState<{ before: string | null; q: string }>({ before: null, q: "" });
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [opening, setOpening] = useState<string | null>(null);
  const [openError, setOpenError] = useState("");
  const openRequest = useRef<AbortController>(null);

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams();
    if (request.before) query.set("before", request.before);
    if (request.q) query.set("q", request.q);
    void getJson<HistoryPage>(translationApi + "/history" + (query.size ? "?" + query : ""), { signal: controller.signal })
      .then((next) => {
        if (controller.signal.aborted) return;
        setPage((previous) => request.before && previous
          ? { batches: [...previous.batches, ...next.batches], next: next.next }
          : next);
      }, (error: unknown) => {
        if (!controller.signal.aborted) {
          setListError(error instanceof Error ? error.message : "Could not load translation history.");
        }
      }).finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [request]);

  useEffect(() => () => openRequest.current?.abort(), []);

  function loadPage(before: string | null, q = request.q) {
    setListError("");
    setLoading(true);
    if (!before) setPage(null);
    setRequest({ before, q });
  }

  async function openBatch(id: string) {
    if (blocked || openRequest.current) return;
    const controller = new AbortController();
    openRequest.current = controller;
    setOpening(id);
    setOpenError("");
    try {
      const batch = await getJson<Batch>(translationApi + "/" + id, { signal: controller.signal });
      if (!controller.signal.aborted) onSelect(batch);
    } catch (error) {
      if (!controller.signal.aborted) {
        setOpenError(error instanceof Error ? error.message : "Could not open the saved batch.");
      }
    } finally {
      openRequest.current = null;
      if (!controller.signal.aborted) setOpening(null);
    }
  }

  return (
    <div className="min-h-0 space-y-3 overflow-y-auto p-4 sm:px-5" aria-busy={loading || Boolean(opening)}>
      {blocked && <p className="rounded-lg bg-muted px-3 py-2 text-sm text-muted-foreground">{blocked}</p>}
      <form role="search" className="flex gap-2" onSubmit={event => { event.preventDefault(); loadPage(null, text.trim()); }}>
        <input type="search" aria-label="Search history by filename" placeholder="Search by image filename"
          maxLength={255} value={text} onChange={event => setText(event.target.value)}
          className="min-w-0 flex-1 rounded-md border bg-background px-2 text-sm" />
        <Button type="submit" variant="outline" size="sm">Search</Button>
        {request.q && <Button type="button" variant="ghost" size="sm" onClick={() => {
          setText(""); loadPage(null, "");
        }}>Clear</Button>}
      </form>
      {openError && <p role="alert" className="text-sm text-destructive">{openError}</p>}
      {page?.batches.length === 0 && <p className="text-sm text-muted-foreground">
        {request.q ? "No saved batches contain a matching filename." : "Your batches will appear here after you submit images."}
      </p>}
      {page && page.batches.length > 0 && (
        <ul className="divide-y overflow-hidden rounded-lg border" aria-label="Saved batches">
          {page.batches.map((entry) => {
            const created = new Date(entry.created_at * 1000);
            const current = entry.id === selectedId;
            const count = entry.total === undefined ? "" : ` · ${entry.total} ${entry.total === 1 ? "image" : "images"}`;
            const label = current ? "Current batch" : statusLabels[entry.status] ?? entry.status.replaceAll("_", " ");
            return (
              <li key={entry.id}>
                <button type="button" disabled={Boolean(blocked || opening || current)}
                  className="flex min-h-19 w-full items-center gap-3 px-3 py-2.5 text-left enabled:cursor-pointer enabled:hover:bg-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                  onClick={() => void openBatch(entry.id)}>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold" title={entry.first_filename ?? undefined}>
                      {entry.first_filename || "Batch " + entry.id.slice(0, 8)}
                    </span>
                    <span className="mt-1 flex flex-wrap items-center gap-x-1 text-xs text-muted-foreground">
                      {languageLabel(entry.source_language)} <ArrowRight className="size-3" aria-hidden="true" /> {languageLabel(entry.target_language)}
                    </span>
                    <span className="mt-1 block text-xs text-muted-foreground"><time dateTime={created.toISOString()}>{dateFormat.format(created)}</time>{count}</span>
                  </span>
                  <span className="max-w-28 rounded-full bg-muted px-2.5 py-1 text-center text-xs text-muted-foreground">{label}</span>
                  {opening === entry.id ? <LoaderCircle className="size-4 shrink-0 animate-spin text-muted-foreground" aria-hidden="true" />
                    : <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />}
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {loading && <p role="status" className="text-sm text-muted-foreground">Loading history…</p>}
      {listError && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-destructive">{listError}</p>
          <Button type="button" variant="outline" size="sm" onClick={() => loadPage(request.before)}>Retry</Button>
        </div>
      )}
      {page?.next && !loading && !listError && (
        <Button type="button" variant="outline" className="w-full" onClick={() => loadPage(page.next)}>Load older batches</Button>
      )}
    </div>
  );
}

export function BatchHistory({ selectedId, blocked, onSelect, onShowResults }: HistoryProps & { onShowResults: () => void }) {
  const [open, setOpen] = useState(false);
  const showResults = useRef(false);

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <Button type="button" variant="ghost" size="sm" aria-label="Translation history" title="Translation history"
          className="px-2 text-muted-foreground">
          <History aria-hidden="true" /><span className="hidden sm:inline">History</span>
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="review-overlay" />
        <Dialog.Content className="history-dialog" onCloseAutoFocus={(event) => {
          if (showResults.current) {
            showResults.current = false;
            event.preventDefault();
            onShowResults();
          }
        }}>
          <div className="flex items-start justify-between gap-3 border-b px-4 py-3 sm:px-5">
            <div>
              <Dialog.Title className="font-semibold">Translation history</Dialog.Title>
              <Dialog.Description className="mt-1 text-sm text-muted-foreground">Open a saved batch to review or download its results.</Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <Button type="button" variant="ghost" size="icon" aria-label="Close history"><X aria-hidden="true" /></Button>
            </Dialog.Close>
          </div>
          {open && <HistoryList selectedId={selectedId} blocked={blocked} onSelect={(batch) => {
            onSelect(batch);
            showResults.current = true;
            setOpen(false);
          }} />}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
