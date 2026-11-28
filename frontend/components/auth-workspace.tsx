"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Script from "next/script";
import Link from "next/link";
import { AdminDashboard } from "@/components/admin-dashboard";
import { Eye, EyeOff, Languages, LoaderCircle, LockKeyhole, Mail } from "lucide-react";
import { ImageTranslator } from "@/components/image-translator";
import { ThemeToggle } from "@/components/theme-toggle";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { WorkspaceSession } from "@/lib/auth";

type AuthFields = Record<string, string>;
type Mode = "sign-in" | "sign-up" | "forgot" | "resend";

const linkErrors: Record<string, string> = {
  "link-expired": "This link has expired or was already used. Sign in if your email is confirmed, or use Resend confirmation or Forgot password to get a new link.",
  "link-browser": "This browser could not complete verification. Sign in if your email is confirmed, or request a new link and open it in the same browser.",
  "link-invalid": "This link could not be verified. Use Resend confirmation or Forgot password to request a new one.",
  "registration-limit": "Your email is confirmed. The workspace may be full or the email may already belong to a member. Contact your administrator.",
  "registration-denied": "This account could not join the workspace. Contact your administrator.",
  "registration-unavailable": "Your email is confirmed. Sign in to finish joining the workspace.",
};

type Turnstile = {
  render: (target: HTMLElement, options: {
    sitekey: string; callback: (token: string) => void; "expired-callback": () => void; theme: "auto";
  }) => string;
  remove: (id: string) => void;
};

function Captcha({ siteKey, onToken }: { siteKey: string; onToken: (token: string) => void }) {
  const target = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const widget = (window as Window & { turnstile?: Turnstile }).turnstile;
    if (!ready || !widget || !target.current) return;
    const id = widget.render(target.current, { sitekey: siteKey, callback: onToken, "expired-callback": () => onToken(""), theme: "auto" });
    return () => widget.remove(id);
  }, [ready, siteKey, onToken]);
  return <><Script src="https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit" onReady={() => setReady(true)} /><div ref={target} /></>;
}

function passwordField(mode: "sign-in" | "sign-up" | "reset", visible: boolean, toggle: () => void) {
  return (
    <div className="grid gap-2">
      <label className="text-sm font-medium" htmlFor="auth-password">{mode === "reset" ? "New password" : "Password"}</label>
      <div className="relative">
        <LockKeyhole className="pointer-events-none absolute top-3.5 left-3 size-4 text-muted-foreground" aria-hidden="true" />
        <input id="auth-password" name="password" type={visible ? "text" : "password"}
          className="h-11 w-full rounded-lg border border-input bg-background pr-11 pl-10 text-sm"
          autoComplete={mode === "sign-in" ? "current-password" : "new-password"} placeholder="Enter your password"
          required maxLength={128} minLength={mode === "sign-in" ? undefined : 12} />
        <Button type="button" variant="ghost" size="icon" className="absolute top-1.5 right-1.5 text-muted-foreground"
          onClick={toggle} aria-label={visible ? "Hide password" : "Show password"}>
          {visible ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
        </Button>
      </div>
      {mode !== "sign-in" && <p className="text-xs text-muted-foreground">Use at least 12 characters.</p>}
    </div>
  );
}

async function authRequest(action = "", fields?: AuthFields) {
  const response = await fetch("/api/auth" + (action ? "/" + action : ""), {
    cache: "no-store",
    ...(fields && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fields) }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail ?? "Try again in a moment.");
  return result;
}

export function AuthWorkspace({ adminOnly = false }: { adminOnly?: boolean }) {
  const [session, setSession] = useState<WorkspaceSession | null>(null);
  const [mode, setMode] = useState<Mode>("sign-in");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [captchaToken, setCaptchaToken] = useState("");
  const [captchaAttempt, setCaptchaAttempt] = useState(0);
  const [enrollment, setEnrollment] = useState<{ factorId: string; secret: string } | null>(null);

  const refreshSession = useCallback(async () => {
    const current: WorkspaceSession = await authRequest();
    setSession(current);
    const url = new URL(window.location.href);
    const status = url.searchParams.get("auth");
    if (status && Object.hasOwn(linkErrors, status)) {
      if (current.state === "signed-out") setError(linkErrors[status]);
      url.searchParams.delete("auth");
      window.history.replaceState(null, "", url);
    }
  }, []);

  useEffect(() => {
    function refresh() {
      void refreshSession().catch((error) => setError(error instanceof Error ? error.message : "Could not check your session."));
    }
    refresh();
    window.addEventListener("image-translate:sign-in-required", refresh);
    return () => window.removeEventListener("image-translate:sign-in-required", refresh);
  }, [refreshSession]);

  function changeMode(next: Mode) {
    setMode(next);
    setVisible(false);
    setError("");
    setNotice("");
    setCaptchaToken("");
  }

  async function act(action: string, fields: AuthFields = {}) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await authRequest(action, fields);
      if (action === "google") {
        window.location.assign(result.url);
      } else if (action === "mfa-enroll") {
        setEnrollment(result);
      } else if (action === "sign-up" || action === "forgot" || action === "resend") {
        if (action === "sign-up") changeMode("sign-in");
        setNotice(result.message);
      } else {
        if (action === "sign-out" || action === "reset") {
          try { sessionStorage.removeItem("image-translate.batch"); } catch {}
          setEnrollment(null);
          changeMode("sign-in");
        }
        await refreshSession();
        if (result.message) setNotice(result.message);
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : "Could not complete the request.");
    } finally {
      setCaptchaToken("");
      setCaptchaAttempt((attempt) => attempt + 1);
      setBusy(false);
    }
  }

  const state = session?.state;
  const signOut = () => void act("sign-out");
  if (!adminOnly && state === "local") return <ImageTranslator />;
  if (state === "member") {
    if (!adminOnly) return <ImageTranslator account={{ email: session?.email, role: session?.role, busy, error, onSignOut: signOut }} />;
    if (session?.role === "admin") return <AdminDashboard onSignOut={signOut} />;
  }

  const factor = enrollment?.factorId ?? session?.factorId;
  const accessDenied = state === "restricted" || (adminOnly && (state === "member" || state === "local"));
  const title = accessDenied ? "Access denied" : state === "setup" ? "Connect Supabase" : state === "mfa" ? "Verify your sign-in"
    : state === "recovery" ? "Set a new password" : mode === "sign-up" ? "Create your account"
      : mode === "forgot" ? "Reset your password" : mode === "resend" ? "Resend confirmation" : "Welcome back";

  function submit(event: FormEvent<HTMLFormElement>, action: string, extra?: AuthFields) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const values = Object.fromEntries([...form].filter(([, value]) => typeof value === "string")) as AuthFields;
    void act(action, { ...values, ...extra });
  }

  return (
    <main className="grid min-h-svh place-items-center p-4 sm:p-8">
      <Card className="translation-panel relative w-full max-w-lg gap-5 rounded-2xl border p-5 sm:p-7">
        <div className="absolute top-4 right-4"><ThemeToggle /></div>
        <header className="space-y-2 text-center">
          <Languages aria-hidden="true" className="brand-icon mx-auto mb-3 size-7" />
          <h1 className="text-lg font-semibold">Image Translate</h1>
          <h2 className="text-base font-semibold">{title}</h2>
          {state === "signed-out" && mode === "sign-in" && <p className="text-sm text-muted-foreground">Sign in to your translation workspace</p>}
        </header>

        {!session && (error ? <Button variant="outline" onClick={() => window.location.reload()}>Try again</Button>
          : <p role="status" className="text-center text-sm text-muted-foreground">Checking your session…</p>)}
        {state === "setup" && <p className="text-sm text-muted-foreground">Add your Supabase project URL and publishable key to the project’s <code>.env</code> file, then restart Image Translate.</p>}
        {accessDenied && <>
          <p role="alert" className="text-sm text-muted-foreground">{session?.message ?? "Administrator access is required."}</p>
          {state !== "local" && <Button variant="outline" onClick={signOut} disabled={busy}>Sign out</Button>}
          {state !== "restricted" && <Button asChild><Link href="/">Go to workspace</Link></Button>}
        </>}

        {state === "signed-out" && (
          <>
            {mode === "sign-in" && session?.google && (
              <div className="space-y-4">
                <Button type="button" variant="outline" className="h-11 w-full" disabled={busy} onClick={() => void act("google")}>
                  Continue with Google
                </Button>
                <div className="flex items-center gap-3 text-xs text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">OR</div>
              </div>
            )}
            <form key={mode} className="space-y-4" onSubmit={(event) => submit(event, mode, { captchaToken })}>
              <div className="grid gap-2">
                <label className="text-sm font-medium" htmlFor="auth-email">Email address</label>
                <div className="relative">
                  <Mail className="pointer-events-none absolute top-3.5 left-3 size-4 text-muted-foreground" aria-hidden="true" />
                  <input id="auth-email" name="email" type="email" required maxLength={254} autoComplete="email" placeholder="Enter your email"
                    className="h-11 w-full rounded-lg border border-input bg-background pr-3 pl-10 text-sm" />
                </div>
              </div>
              {(mode === "sign-in" || mode === "sign-up") && passwordField(mode, visible, () => setVisible(!visible))}
              {mode === "sign-in" && <div className="flex flex-wrap justify-between gap-2">
                <button type="button" className="brand-icon text-sm hover:underline" onClick={() => changeMode("resend")}>Resend confirmation</button>
                <button type="button" className="brand-icon text-sm hover:underline" onClick={() => changeMode("forgot")}>Forgot password?</button>
              </div>}
              {session?.captchaSiteKey && <Captcha key={captchaAttempt} siteKey={session.captchaSiteKey} onToken={setCaptchaToken} />}
              <Button className="translate-button h-11 w-full" disabled={busy || Boolean(session?.captchaSiteKey && !captchaToken)} type="submit">
                {busy && <LoaderCircle className="animate-spin" aria-hidden="true" />}
                {mode === "sign-up" ? "Create account" : mode === "forgot" ? "Send reset link"
                  : mode === "resend" ? "Send confirmation link" : "Sign in"}
              </Button>
            </form>
            <p className="text-center text-sm text-muted-foreground">
              {mode === "sign-in" ? (session?.selfRegistration
                ? <>New to Image Translate? <button type="button" className="brand-icon hover:underline" onClick={() => changeMode("sign-up")}>Create account</button></>
                : "Need access? Contact your administrator.")
                : <button type="button" className="brand-icon hover:underline" onClick={() => changeMode("sign-in")}>Back to sign in</button>}
            </p>
          </>
        )}
        {state === "recovery" && (
          <form className="space-y-4" onSubmit={(event) => submit(event, "reset")}>
            {passwordField("reset", visible, () => setVisible(!visible))}
            <Button className="translate-button h-11 w-full" type="submit" disabled={busy}>Save new password</Button>
          </form>
        )}
        {state === "mfa" && (
          <div className="space-y-4">
            {!factor && <Button className="w-full" disabled={busy} onClick={() => void act("mfa-enroll")}>Set up an authenticator</Button>}
            {enrollment && <p className="rounded-lg bg-muted p-3 text-sm">Add this key to your authenticator app <code className="mt-2 block break-all font-semibold">{enrollment.secret}</code></p>}
            {factor && <form className="space-y-3" onSubmit={(event) => submit(event, "mfa-verify", { factorId: factor })}>
              <label className="block text-sm font-medium" htmlFor="auth-code">Authenticator code</label>
              <input id="auth-code" name="code" className="h-11 w-full rounded-lg border border-input bg-background px-3" inputMode="numeric" autoComplete="one-time-code" required pattern="[0-9]{6}" />
              <Button className="w-full" type="submit" disabled={busy}>Verify code</Button>
            </form>}
            <Button variant="ghost" className="w-full" disabled={busy} onClick={() => void act("sign-out")}>Sign out</Button>
          </div>
        )}
        {notice && <p role="status" className="text-center text-sm text-muted-foreground">{notice}</p>}
        {error && <p role="alert" className="text-center text-sm text-destructive">{error}</p>}
      </Card>
    </main>
  );
}
