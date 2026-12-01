"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Plus, RefreshCw, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ThemeToggle } from "@/components/theme-toggle";
import { getJson, queueLabel, TranslationRequestError, type QueueStatus } from "@/lib/translation";

type JobSummary = { id: string; email: string | null; status: string; priority: number; total: number; processed: number };

type Dashboard = {
  capacity: number;
  account_management: boolean;
  counts: Record<string, number>;
  members: { id: string; email: string; enabled: boolean; used: number; monthly_quota: number }[];
  batches: JobSummary[];
  queue: (JobSummary & { queue: QueueStatus; can_prioritize: boolean })[];
};

const field = "h-9 min-w-0 rounded-md border border-input bg-background px-2 text-sm";

export function AdminDashboard({ onSignOut }: { onSignOut: () => void }) {
  const [data, setData] = useState<Dashboard>();
  const [error, setError] = useState("");
  const [offline, setOffline] = useState(false);
  const [saving, setSaving] = useState(false);
  const [add, setAdd] = useState(false);
  const [existing, setExisting] = useState(false);
  const refresh = useCallback(() => getJson<Dashboard>("/api/admin", { cache: "no-store" }).then(
    (dashboard) => { setData(dashboard); setOffline(false); },
    (error: unknown) => {
      const unavailable = error instanceof TranslationRequestError && error.status === 503;
      setOffline(unavailable);
      setError(unavailable ? "" : error instanceof Error ? error.message : "Could not load the dashboard.");
    },
  ), []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 8000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function save(path: string, method: "POST" | "PATCH", values: Record<string, string | boolean | number>) {
    setSaving(true);
    setError("");
    try {
      await getJson("/api/admin/" + path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      await refresh();
      return true;
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not save the change.");
      return false;
    } finally {
      setSaving(false);
    }
  }

  function addMember(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form)) as Record<string, string>;
    void save("members", "POST", values).then((ok) => {
      if (ok) { form.reset(); setAdd(false); }
    });
  }

  return (
    <main className="mx-auto max-w-5xl space-y-4 p-4 sm:p-8">
      <Card className="gap-4 p-4 sm:p-6">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="flex items-center gap-2 font-semibold"><ShieldCheck className="brand-icon size-5" />Admin Dashboard</h1>
          <div className="flex items-center gap-2">
            <Button asChild variant="outline"><Link href="/">Workspace</Link></Button>
            <Button variant="ghost" onClick={onSignOut}>Sign out</Button>
            <ThemeToggle />
          </div>
        </header>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {offline && <p role="alert" className="text-sm text-destructive">
          Translation service unavailable. Check the backend on the host. For a local Windows installation, run <code>translate_images.cmd backend</code>.
        </p>}
        {!data && <Button variant="outline" className="w-fit" onClick={() => void refresh()}><RefreshCw aria-hidden="true" /> Refresh dashboard</Button>}
        {data && (
          <>
            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {[
                ["Member capacity", data.capacity], ["Active members", data.members.filter((member) => member.enabled).length],
                ["Images translated", (data.counts.succeeded ?? 0) + (data.counts.reused ?? 0) + (data.counts.needs_review ?? 0)],
                ["Failed images", data.counts.failed ?? 0],
              ].map(([label, value]) => <div key={label} className="rounded-lg border p-3"><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-2 text-xl font-semibold">{value}</dd></div>)}
            </dl>
            <section aria-labelledby="members-heading" className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h2 id="members-heading" className="font-semibold">Member management</h2>
                <Button disabled={!data.account_management || saving} onClick={() => setAdd(!add)}><Plus aria-hidden="true" /> Add member</Button>
              </div>
              {!data.account_management && <p className="text-sm text-muted-foreground">Set the server’s Supabase secret key to add accounts or reset passwords.</p>}
              {add && (
                <form onSubmit={addMember} className="grid gap-3 rounded-lg border p-3">
                  <label className="text-sm">Account type <select className={field} value={existing ? "existing" : "new"} onChange={(event) => setExisting(event.target.value === "existing")}><option value="new">Create account</option><option value="existing">Add existing account</option></select></label>
                  <label className="grid gap-1 text-sm">Email address <input className={field} required type="email" name="email" maxLength={254} /></label>
                  {existing ? <label className="grid gap-1 text-sm">Supabase user ID <input key="id" className={field} required name="user_id" /></label>
                    : <label className="grid gap-1 text-sm">Initial password <input key="password" className={field} required name="password" type="password" minLength={12} maxLength={128} autoComplete="new-password" /></label>}
                  <Button type="submit" disabled={saving} className="w-fit">Save member</Button>
                </form>
              )}
              {!data.members.length && <p className="text-sm text-muted-foreground">No members have been added.</p>}
              <ul className="divide-y rounded-lg border">
                {data.members.map((member) => <li key={member.id} className="space-y-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="break-all text-sm font-medium">{member.email}</span>
                    <span className="text-xs text-muted-foreground">{member.enabled ? "Active" : "Disabled"}</span>
                    <Button variant="outline" disabled={saving} onClick={() => void save(`members/${member.id}`, "PATCH", { enabled: !member.enabled })}>
                      {member.enabled ? "Disable access" : "Enable access"}
                    </Button>
                  </div>
                  <div className="flex flex-wrap items-start gap-3">
                    <form className="flex flex-wrap items-center gap-2" onSubmit={(event) => {
                      event.preventDefault();
                      void save(`members/${member.id}`, "PATCH", { monthly_quota: Number(new FormData(event.currentTarget).get("quota")) });
                    }}>
                      <label className="text-xs text-muted-foreground">Monthly quota <input key={member.monthly_quota} name="quota" type="number" required min={1} max={1000000} defaultValue={member.monthly_quota} className={`${field} w-24`} /></label>
                      <Button type="submit" variant="outline" size="sm" disabled={saving}>Save quota</Button>
                      <span className="text-xs text-muted-foreground">{member.used} submitted this month</span>
                    </form>
                    {data.account_management && <details className="text-sm"><summary className="cursor-pointer py-1">Reset password</summary>
                      <form className="mt-2 flex flex-wrap gap-2" onSubmit={(event) => {
                        event.preventDefault();
                        const form = event.currentTarget;
                        const password = String(new FormData(form).get("password"));
                        void save(`members/${member.id}/password`, "POST", { password }).then((ok) => { if (ok) form.reset(); });
                      }}>
                        <input type="password" required minLength={12} maxLength={128} name="password" aria-label="New password" autoComplete="new-password" className={field} />
                        <Button type="submit" size="sm" disabled={saving}>Set password</Button>
                      </form>
                    </details>}
                  </div>
                </li>)}
              </ul>
            </section>
            <section aria-labelledby="queue-heading" className="space-y-2">
              <h2 id="queue-heading" className="font-semibold">Central job queue</h2>
              <p className="text-xs text-muted-foreground">One image at a time, with turns shared across workspaces.</p>
              {!data.queue?.length && <p className="text-sm text-muted-foreground">The queue is empty.</p>}
              {Boolean(data.queue?.length) && (
                <ul className="divide-y rounded-lg border">
                  {data.queue.map((job) => <li key={job.id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                    <span>{job.email ?? "Administrator"} <code className="text-xs text-muted-foreground">{job.id.slice(0, 8)}</code></span>
                    <span className="text-muted-foreground">{queueLabel(job.queue)} · {job.processed} / {job.total}</span>
                    {Boolean(job.can_prioritize) && <select aria-label={"Priority for " + job.id.slice(0, 8)} className={field} disabled={saving} value={job.priority}
                      onChange={(event) => void save(`jobs/${job.id}/priority`, "PATCH", { priority: Number(event.target.value) })}>
                      <option value={0}>Normal</option><option value={1}>High</option><option value={2}>Urgent</option>
                    </select>}
                  </li>)}
                </ul>
              )}
            </section>
            <section aria-labelledby="jobs-heading" className="space-y-2">
              <h2 id="jobs-heading" className="font-semibold">Recent finished batches</h2>
              {!data.batches.length && <p className="text-sm text-muted-foreground">No finished batches yet.</p>}
              <ul className="divide-y rounded-lg border">
                {data.batches.map((job) => <li key={job.id} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                  <span>{job.email ?? "Administrator"} <code className="text-xs text-muted-foreground">{job.id.slice(0, 8)}</code></span>
                  <span className="text-muted-foreground">{job.status.replaceAll("_", " ")} · {job.processed} / {job.total}</span>
                </li>)}
              </ul>
            </section>
          </>
        )}
      </Card>
    </main>
  );
}
