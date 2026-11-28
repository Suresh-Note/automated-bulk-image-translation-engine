import { cookies } from "next/headers";
import { authClient, authSettings, authorizedBackend, privateHeaders, recoveryCookie, requireSameOrigin, sessionCookie } from "@/lib/auth-server";
import type { WorkspaceSession } from "@/lib/auth";
import { ApiError, backendRequest, projectSettings } from "@/lib/translation-server";

type Context = { params: Promise<{ parts?: string[] }> };
type AuthSettings = Awaited<ReturnType<typeof authSettings>>;

function json(body: unknown, status = 200) {
  return Response.json(body, { status, headers: privateHeaders });
}

function failure(error: unknown) {
  if (error instanceof ApiError) return json({ detail: error.message }, error.status);
  return json({ detail: "Could not connect to Supabase Auth. Check the project settings and try again." }, 503);
}

async function clearSession() {
  const store = await cookies();
  for (const { name } of store.getAll()) {
    if (name === recoveryCookie || name === sessionCookie || name.startsWith(sessionCookie + ".") ||
        name.startsWith(sessionCookie + "-")) store.delete(name);
  }
}

function signedOut(settings: AuthSettings) {
  return json({ state: "signed-out", google: settings.google, selfRegistration: settings.selfRegistration,
    captchaSiteKey: settings.captchaSiteKey } satisfies WorkspaceSession);
}

async function enterWorkspace(settings: AuthSettings, token: string) {
  const { backend } = await projectSettings();
  const headers = { Authorization: "Bearer " + token };
  try {
    await backendRequest(backend, "/session", { headers });
  } catch (error) {
    if (!settings.selfRegistration || !(error instanceof ApiError) || error.status !== 403) throw error;
    await backendRequest(backend, "/session/register", { method: "POST", headers, signal: AbortSignal.timeout(22000) });
  }
}

export async function GET(request: Request, { params }: Context) {
  try {
    const { parts = [] } = await params;
    const settings = await authSettings();
    if (parts.join("/") === "callback" && settings.configured && settings.mode === "supabase") {
      const query = new URL(request.url).searchParams;
      const code = query.get("code");
      const url = new URL("/", settings.origin);
      if (!code) {
        url.searchParams.set("auth", query.get("error_code") === "otp_expired" ? "link-expired" : "link-invalid");
      } else {
        const client = await authClient(settings);
        const { data, error } = await client.auth.exchangeCodeForSession(code);
        if (error || !data.session) {
          const browserMismatch = error?.name === "AuthPKCECodeVerifierMissingError" || error?.code === "bad_code_verifier";
          url.searchParams.set("auth", browserMismatch ? "link-browser" : "link-expired");
        }
        else if ("redirectType" in data && data.redirectType === "recovery") {
          (await cookies()).set(recoveryCookie, data.user.id, {
            maxAge: 600, httpOnly: true, secure: settings.secure, sameSite: "lax", path: "/",
          });
        } else if (settings.selfRegistration && !settings.requireMfa) {
          try {
            await enterWorkspace(settings, data.session.access_token);
          } catch (error) {
            await clearSession();
            const status = error instanceof ApiError ? error.status : 500;
            url.searchParams.set("auth", status === 409 ? "registration-limit" : status === 403 ? "registration-denied" : "registration-unavailable");
          }
        }
      }
      return new Response(null, { status: 303, headers: { ...privateHeaders, Location: url.toString() } });
    }
    if (parts.length) return json({ detail: "Page unavailable." }, 404);
    if (settings.mode === "local") return json({ state: "local" } satisfies WorkspaceSession);
    if (!settings.configured) return json({ state: "setup" } satisfies WorkspaceSession);

    const client = await authClient(settings);
    const { data } = await client.auth.getClaims();
    const claims = data?.claims;
    if (!claims || claims.role !== "authenticated" || claims.iss !== settings.url + "/auth/v1") {
      return signedOut(settings);
    }
    if (settings.requireMfa && claims.aal !== "aal2") {
      const { data: factors, error } = await client.auth.mfa.listFactors();
      if (error) throw error;
      return json({ state: "mfa", factorId: factors.totp.find((item) => item.status === "verified")?.id } satisfies WorkspaceSession);
    }
    const { backend } = await projectSettings();
    let role: WorkspaceSession["role"];
    try {
      ({ role } = await authorizedBackend(backend, settings));
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) {
        return json({ state: "restricted", message: error.message } satisfies WorkspaceSession);
      }
      if (error instanceof ApiError && error.status === 401) {
        await clearSession();
        return signedOut(settings);
      }
      throw error;
    }
    const recovery = (await cookies()).get(recoveryCookie)?.value === claims.sub;
    return json({ state: recovery ? "recovery" : "member", email: claims.email, role } satisfies WorkspaceSession);
  } catch (error) {
    return failure(error);
  }
}

export async function POST(request: Request, { params }: Context) {
  try {
    const { parts = [] } = await params;
    if (parts.length > 1) return json({ detail: "Page unavailable." }, 404);
    const [action] = parts;
    const settings = await authSettings();
    requireSameOrigin(request, settings);
    if (action === "sign-up" && !settings.selfRegistration) return json({ detail: "Contact your administrator to join this workspace." }, 403);
    const pendingVerifier = ["sign-up", "resend", "forgot"].includes(action) ? [] as (() => void)[] : undefined;
    const client = await authClient(settings, pendingVerifier);
    const store = await cookies();

    if (action === "sign-out") {
      try {
        const { data } = await client.auth.getSession();
        try {
          if (data.session) {
            const { backend } = await projectSettings();
            await backendRequest(backend, "/session/logout", {
              method: "POST", headers: { Authorization: "Bearer " + data.session.access_token }, signal: AbortSignal.timeout(5000),
            });
          }
        } finally {
          await client.auth.signOut({ scope: "local" });
        }
      } catch {
        // Clear the browser session even if a provider or local service is unavailable.
      } finally {
        await clearSession();
      }
      return json({});
    }
    if (Number(request.headers.get("content-length")) > 16384) return json({ detail: "Request is too large." }, 413);
    const input = await request.json().catch(() => null);
    const text = (name: string) => typeof input?.[name] === "string" ? input[name] as string : "";
    const callback = settings.origin + "/api/auth/callback";

    if (action === "google" && settings.google) {
      const { data, error } = await client.auth.signInWithOAuth({ provider: "google", options: { redirectTo: callback } });
      if (error || !data.url || new URL(data.url).origin !== settings.url) return json({ detail: "Google sign-in is unavailable." }, 503);
      return json({ url: data.url });
    }
    if (action === "sign-up" || action === "sign-in" || action === "forgot" || action === "resend") {
      const email = text("email").trim();
      const password = text("password");
      const captchaToken = text("captchaToken") || undefined;
      if (email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return json({ detail: "Enter a valid email address." }, 422);
      if (settings.captchaSiteKey && !captchaToken) return json({ detail: "Complete the verification challenge." }, 422);
      if ((action === "sign-in" || action === "sign-up") &&
          (!password || password.length > 128 || (action === "sign-up" && password.length < 12))) {
        return json({ detail: action === "sign-up" ? "Choose a password with at least 12 characters." : "Enter your password." }, 422);
      }
      if (action === "sign-in") {
        const { data, error } = await client.auth.signInWithPassword({ email, password, options: { captchaToken } });
        if (error) return json({ detail: "Sign-in failed. Check your details and confirm your email." }, error.status === 429 ? 429 : 401);
        if (data.session && !settings.requireMfa) {
          try {
            await enterWorkspace(settings, data.session.access_token);
          } catch (error) {
            await clearSession();
            throw error;
          }
        }
        return json({});
      }
      const { data, error } = action === "sign-up"
        ? await client.auth.signUp({ email, password, options: { emailRedirectTo: callback, captchaToken } })
        : action === "resend"
          ? await client.auth.resend({ type: "signup", email, options: { emailRedirectTo: callback, captchaToken } })
          : await client.auth.resetPasswordForEmail(email, { redirectTo: callback, captchaToken });
      if (action === "sign-up" && data && "session" in data && data.session) {
        await clearSession();
        return json({ detail: "Enable Confirm Email in Supabase before accepting registrations." }, 503);
      }
      if (!error) pendingVerifier?.forEach((write) => write());
      if (error?.code === "signup_disabled") return json({ detail: "Registration is disabled in this Supabase project. Contact your administrator." }, 403);
      if (error?.status === 429) return json({ detail: "Too many requests. Try again later." }, 429);
      if (error?.code === "captcha_failed") return json({ detail: "Complete the verification challenge again." }, 422);
      if (error?.code === "weak_password") return json({ detail: "Choose a stronger password." }, 422);
      if (error?.code === "email_address_not_authorized") return json({ detail: "Supabase email delivery is limited to project team members. Ask the project owner to configure email delivery." }, 403);
      if (error?.status && error.status >= 500) return json({ detail: "Email sign-in is temporarily unavailable." }, 503);
      return json({ message: action === "forgot"
        ? "If an account exists, check your email for a reset link. Open the newest link in this browser."
        : action === "resend"
          ? "If your email still needs confirmation, check your inbox. Open the newest link in this browser."
          : "Check your email for a confirmation link. Open the newest link in this browser." });
    }

    const { data } = await client.auth.getClaims();
    const claims = data?.claims;
    if (!claims || claims.role !== "authenticated" || claims.iss !== settings.url + "/auth/v1") {
      return json({ detail: "Sign in to continue." }, 401);
    }
    if (action === "reset") {
      if (store.get(recoveryCookie)?.value !== claims.sub || (settings.requireMfa && claims.aal !== "aal2")) {
        return json({ detail: "Open a valid password reset link and complete verification." }, 403);
      }
      const password = text("password");
      if (password.length < 12 || password.length > 128) return json({ detail: "Choose a password with at least 12 characters." }, 422);
      const { backend } = await projectSettings();
      await authorizedBackend(backend, settings);
      const { error } = await client.auth.updateUser({ password });
      if (error) return json({ detail: "Choose a different password or request a new reset link." }, 422);
      try {
        await client.auth.signOut({ scope: "global" });
      } finally {
        await clearSession();
      }
      return json({ message: "Password updated. Sign in with your new password." });
    }
    if (action === "mfa-enroll" && settings.requireMfa) {
      const { data: factors, error } = await client.auth.mfa.listFactors();
      if (error || factors.all.some((item) => item.status === "verified")) return json({ detail: "Use your configured authenticator." }, 403);
      const { data: factor, error: enrollError } = await client.auth.mfa.enroll({ factorType: "totp" });
      if (enrollError) return json({ detail: "Could not add an authenticator." }, 422);
      return json({ factorId: factor.id, secret: factor.totp.secret });
    }
    if (action === "mfa-verify" && settings.requireMfa) {
      const code = text("code");
      const factorId = text("factorId");
      if (!/^\d{6}$/.test(code) || !/^[0-9a-f-]{36}$/.test(factorId)) return json({ detail: "Enter the six-digit authenticator code." }, 422);
      const { data: verified, error } = await client.auth.mfa.challengeAndVerify({ factorId, code });
      if (error) return json({ detail: "The authenticator code could not be verified. Try a new code." }, error.status === 429 ? 429 : 422);
      await enterWorkspace(settings, verified.access_token);
      return json({});
    }
    return json({ detail: "Page unavailable." }, 404);
  } catch (error) {
    return failure(error);
  }
}
