import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import { ApiError, backendRequest, projectEnvironment } from "./translation-server";

export const privateHeaders = { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff" };
export const sessionCookie = "image-translate-auth";
export const recoveryCookie = "image-translate-recovery";
const userIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export async function authSettings() {
  const { read } = await projectEnvironment();
  const mode = read("AUTH_MODE") ?? "supabase";
  const requireMfa = read("AUTH_REQUIRE_MFA") === "true";
  const selfRegistration = (read("AUTH_SELF_REGISTRATION") ?? "true").trim().toLowerCase() === "true";
  if (mode !== "local" && mode !== "supabase") throw new ApiError("Check AUTH_MODE in the project .env file.", 503);

  const origin = new URL(read("APP_ORIGIN") ?? "http://127.0.0.1:3000");
  if (origin.username || origin.password || origin.pathname !== "/" || origin.search || origin.hash ||
      (origin.protocol !== "https:" && !(origin.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(origin.hostname)))) {
    throw new ApiError("Set APP_ORIGIN to the app's HTTPS address or a local loopback address.", 503);
  }
  if (mode === "local" && !["127.0.0.1", "localhost", "[::1]"].includes(origin.hostname)) {
    throw new ApiError("Local mode requires a loopback address.", 503);
  }

  const provider = read("SUPABASE_URL")?.trim();
  const key = read("SUPABASE_PUBLISHABLE_KEY")?.trim();
  const providerUrl = provider ? new URL(provider) : null;
  const configured = Boolean(providerUrl && providerUrl.protocol === "https:" && providerUrl.pathname === "/" &&
    !providerUrl.username && !providerUrl.password && !providerUrl.search && !providerUrl.hash && key?.startsWith("sb_publishable_"));

  return {
    mode, origin: origin.origin, secure: origin.protocol === "https:",
    configured, url: providerUrl?.origin ?? "", key: key ?? "", requireMfa, selfRegistration,
    google: read("AUTH_GOOGLE_ENABLED") === "true", captchaSiteKey: read("AUTH_TURNSTILE_SITE_KEY") ?? "",
  };
}

export function requireSameOrigin(request: Request, settings: Awaited<ReturnType<typeof authSettings>>) {
  if (request.headers.get("origin") !== settings.origin) {
    throw new ApiError("Open Image Translate at its configured address to continue.", 403);
  }
}

export async function authClient(settings: Awaited<ReturnType<typeof authSettings>>, pendingVerifier?: (() => void)[]) {
  if (settings.mode !== "supabase" || !settings.configured) throw new ApiError("Supabase Auth is not configured.", 503);
  const store = await cookies();
  return createServerClient(settings.url, settings.key, {
    cookieOptions: { name: sessionCookie, httpOnly: true, secure: settings.secure, sameSite: "lax", path: "/" },
    cookies: {
      getAll: () => store.getAll(),
      setAll: (changes) => {
        const verifier = sessionCookie + "-code-verifier";
        for (const { name, value, options } of changes) {
          const write = () => store.set(name, value, options);
          if (pendingVerifier && (name === verifier || name.startsWith(verifier + "."))) {
            // A rejected email request must leave the previous link's verifier in the browser.
            pendingVerifier.push(write);
          } else {
            write();
          }
        }
      },
    },
  });
}

export async function authorizedBackend(backend: string, settings: Awaited<ReturnType<typeof authSettings>>) {
  let token: string | undefined;
  if (settings.mode === "supabase") {
    const client = await authClient(settings);
    const { data } = await client.auth.getSession();
    token = data.session?.access_token;
    if (!token) throw new ApiError("Sign in to access Image Translate.", 401);
  }
  function request(endpoint: string, options?: RequestInit) {
    const headers = new Headers(options?.headers);
    if (token) headers.set("Authorization", "Bearer " + token);
    return backendRequest(backend, endpoint, { ...options, headers });
  }
  // The API verifies JWTs and rejects requests when either process uses a different auth mode.
  const { mode, owner_id: owner, role } = await (await request("/session")).json();
  if (mode !== settings.mode || (mode === "supabase" &&
      (typeof owner !== "string" || !userIdPattern.test(owner) || (role !== "member" && role !== "admin")))) {
    throw new ApiError("Restart Image Translate so its services use the same authentication settings.", 503);
  }
  return { request, owner: mode === "supabase" ? owner as string : "", role: role === "admin" ? "admin" as const : "member" as const };
}
