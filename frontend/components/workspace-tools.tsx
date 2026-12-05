"use client";

import { useEffect, useState } from "react";
import { BatchResults } from "@/components/batch-results";
import { Button } from "@/components/ui/button";
import { getJson, languageLabel, translationApi, type Batch } from "@/lib/translation";

function useWorkspaceData<T>(path: string, version = 0) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ key: string; data?: T; error?: string }>();
  const key = JSON.stringify([path, attempt, version]);
  useEffect(() => {
    const controller = new AbortController();
    void getJson<T>(translationApi + "/" + path, { signal: controller.signal }).then(data => {
      if (!controller.signal.aborted) setResult({ key, data });
    }, (error: Error) => {
      if (!controller.signal.aborted) setResult({ key, error: error.message });
    });
    return () => controller.abort();
  }, [path, key]);
  return { ...(result?.key === key ? result : {}), refresh: () => setAttempt(value => value + 1) };
}

type InboxItem = { batch_id: string; position: number; filename: string; source_language: string; target_language: string };

function ReviewInbox({ onUpdate }: { onUpdate: (batch: Batch) => void }) {
  const [pages, setPages] = useState<string[]>([""]);
  const cursor = pages[pages.length - 1];
  const { data, error, refresh } = useWorkspaceData<{ items: InboxItem[]; next: string | null }>(
    "review-inbox" + (cursor ? "?" + new URLSearchParams({ cursor }) : ""));
  const [active, setActive] = useState<{ batch: Batch; position: number }>();
  const [opening, setOpening] = useState(false);
  const [notice, setNotice] = useState("");

  async function open(item: InboxItem) {
    setOpening(true);
    setNotice("");
    try {
      const batch = await getJson<Batch>(translationApi + "/" + item.batch_id);
      if (batch.images.some(image => image.position === item.position && image.status === "needs_review" && image.output_path)) {
        setActive({ batch, position: item.position });
      } else {
        setNotice("This image is no longer awaiting review.");
        refresh();
      }
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not open the image.");
    } finally {
      setOpening(false);
    }
  }

  return <section aria-label="Images awaiting review" className="space-y-2 rounded-lg border p-3">
    <div className="flex items-center justify-between"><h2 className="text-sm font-semibold">Images awaiting review</h2>
      <Button variant="ghost" size="sm" onClick={refresh}>Refresh inbox</Button></div>
    {error && <p role="alert">{error}</p>}
    {!data && !error && <p role="status">Loading images…</p>}
    {notice && <p role="status">{notice}</p>}
    {data && !data.items.length && <p>{cursor ? "No more images on this page." : "No images awaiting review."}</p>}
    {data && <ul className="max-h-64 divide-y overflow-y-auto">{data.items.map(item =>
      <li key={item.batch_id + ":" + item.position}>
        <button className="w-full px-2 py-2 text-left text-sm hover:bg-muted" disabled={opening} onClick={() => void open(item)}>
          <strong className="break-all">{item.filename}</strong>
          <span className="block text-xs text-muted-foreground">{languageLabel(item.source_language)} → {languageLabel(item.target_language)} · Batch {item.batch_id.slice(0, 8)}</span>
        </button>
      </li>)}</ul>}
    {pages.length > 1 && <Button variant="outline" size="sm" onClick={() => setPages(p => p.slice(0, -1))}>Previous page</Button>}
    {data?.next && <Button variant="outline" size="sm" onClick={() => setPages([...pages, data.next!])}>Next page</Button>}
    {active && <BatchResults batch={active.batch} inbox={{ position: active.position, close: () => setActive(undefined) }}
      onUpdate={updated => { setActive(undefined); onUpdate(updated); refresh(); }} />}
  </section>;
}

type Usage = { month: string; submitted: number; translated: number; approved: number; failed: number };

function MonthlyUsage({ version }: { version: number }) {
  const { data, error, refresh } = useWorkspaceData<Usage>("monthly-usage", version);
  return <section aria-label="Monthly image usage" className="space-y-2 rounded-lg border p-3">
    <div className="flex items-center justify-between"><h2 className="text-sm font-semibold">Monthly image usage {data && "· " + data.month + " UTC"}</h2>
      <Button variant="ghost" size="sm" onClick={refresh}>Refresh usage</Button></div>
    {error && <p role="alert">{error}</p>}
    {!data && !error && <p role="status">Loading usage…</p>}
    {data && <>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">{(["submitted", "translated", "approved", "failed"] as const).map(key =>
        <div key={key}><dt className="text-xs capitalize text-muted-foreground">{key}</dt><dd>{data[key].toLocaleString()}</dd></div>)}</dl>
      <p className="text-xs">{data.submitted.toLocaleString()} of 3,000 images submitted toward the monthly target</p>
      <progress aria-label="Monthly submission target" className="w-full" max={3000} value={Math.min(data.submitted, 3000)} />
    </>}
  </section>;
}

type Pair = { source: string; target: string };
type Props = Pair & { disabled: boolean; version: number; apply: (pair: Pair) => void; onUpdate: (batch: Batch) => void };

function LanguagePresets({ source, target, disabled, apply }: Pick<Props, "source" | "target" | "disabled" | "apply">) {
  const { data, error, refresh } = useWorkspaceData<Pair[]>("language-presets");
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState("");
  async function update(pair: Pair, action: "save" | "remove") {
    setSaving(true);
    setFailure("");
    try {
      await getJson(translationApi + "/language-presets", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...pair, action }) });
      refresh();
    } catch (error) { setFailure(error instanceof Error ? error.message : "Could not update preset."); }
    finally { setSaving(false); }
  }
  const saved = data?.some(pair => pair.source === source && pair.target === target);
  return <section aria-label="Saved language pairs" className="space-y-2 rounded-lg border p-3">
    <Button size="sm" variant="outline" disabled={!data || saving || disabled || saved || source === target}
      onClick={() => void update({ source, target }, "save")}>{saved ? "Current pair saved" : "Save current language pair"}</Button>
    {(error || failure) && <p role="alert">{error || failure} <button type="button" onClick={refresh}>Refresh presets</button></p>}
    {!data && !error && <p role="status">Loading presets…</p>}
    {data?.map(pair => {
      const label = languageLabel(pair.source) + " → " + languageLabel(pair.target);
      return <div key={pair.source + ":" + pair.target} className="flex items-center justify-between gap-2">
        <Button variant="outline" size="sm" disabled={disabled || saving} onClick={() => apply(pair)}>{label}</Button>
        <Button variant="ghost" size="sm" disabled={saving} aria-label={"Remove " + label} onClick={() => void update(pair, "remove")}>Remove</Button>
      </div>;
    })}
  </section>;
}

export function WorkspaceTools(props: Props) {
  const [panel, setPanel] = useState("");
  return <>
    <div className="flex flex-wrap gap-2">{["Review inbox", "Monthly usage", "Language presets"].map(name =>
      <Button key={name} size="sm" variant={panel === name ? "secondary" : "outline"} aria-expanded={panel === name}
        onClick={() => setPanel(panel === name ? "" : name)}>{name}</Button>)}</div>
    {panel === "Review inbox" && <ReviewInbox onUpdate={props.onUpdate} />}
    {panel === "Monthly usage" && <MonthlyUsage version={props.version} />}
    {panel === "Language presets" && <LanguagePresets {...props} />}
  </>;
}
