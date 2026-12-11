import scoutManifest from "../extension/static/manifest.json" with { type: "json" };

/** Local session handles stay inside the dashboard and trusted Scout worker. */
export const ENGINE_ORIGIN = "http://127.0.0.1:8787";
export const SCOUT_OWNER_KEY = "shortforge-scout-owner";
const ACCOUNT_SESSION_KEY = "shortforge-browser-session";
const ACCOUNT_SESSION_HEADER = "X-ShortForge-Session";
let memorySession = "";
let useMemorySession = false;
let expectedOwner = "";
export function setEngineAccount(owner: string) {
  if (expectedOwner === owner) return;
  expectedOwner = owner;
  if (inExtension())
    void bridge()
      ?.storage?.local.set({ [SCOUT_OWNER_KEY]: owner })
      .catch(() => {});
}
type Bridge = {
  runtime?: {
    getManifest?: () => { version: string };
    reload?: () => void;
    sendMessage: (
      id: string,
      message: unknown,
    ) => Promise<{ connected?: boolean; error?: string }>;
  };
  storage?: {
    local: {
      get: (key: string) => Promise<Record<string, unknown>>;
      set: (value: Record<string, unknown>) => Promise<void>;
      remove: (key: string) => Promise<void>;
      setAccessLevel?: (value: {
        accessLevel: "TRUSTED_CONTEXTS";
      }) => Promise<void>;
    };
    onChanged?: {
      addListener: (fn: (changes: Record<string, unknown>) => void) => void;
      removeListener: (fn: (changes: Record<string, unknown>) => void) => void;
    };
  };
};
const bridge = () =>
  (globalThis as typeof globalThis & { chrome?: Bridge }).chrome;
export const inExtension = () =>
  typeof location !== "undefined" && location.protocol === "chrome-extension:";
// Unpacked extensions keep their old manifest and worker when a checkout is
// rebuilt. Opening Scout applies a newer installed build to this extension.
if (inExtension()) {
  const runtime = bridge()?.runtime;
  const installed = runtime?.getManifest?.().version;
  if (
    installed &&
    scoutManifest.version.localeCompare(installed, "en", { numeric: true }) > 0
  )
    runtime?.reload?.();
}
const prefix = () =>
  inExtension() || typeof window === "undefined" ? ENGINE_ORIGIN : "";

async function browserSession(): Promise<string> {
  if (useMemorySession) return memorySession;
  try {
    const storage = bridge()?.storage?.local;
    const value = storage
      ? (await storage.get(ACCOUNT_SESSION_KEY))[ACCOUNT_SESSION_KEY]
      : (sessionStorage.getItem(ACCOUNT_SESSION_KEY) ??
        localStorage.getItem(ACCOUNT_SESSION_KEY));
    return typeof value === "string" ? value : "";
  } catch {
    return memorySession;
  }
}

export async function saveBrowserSession(
  value: string,
  owner?: string,
): Promise<void> {
  memorySession = value;
  try {
    const storage = bridge()?.storage?.local;
    if (storage) {
      await storage.setAccessLevel?.({ accessLevel: "TRUSTED_CONTEXTS" });
      await storage.set({
        [ACCOUNT_SESSION_KEY]: value,
        ...(owner ? { [SCOUT_OWNER_KEY]: owner } : {}),
      });
    } else {
      sessionStorage.setItem(ACCOUNT_SESSION_KEY, value);
    }
  } catch {
    // The active tab can still complete sign-in when persistent storage is unavailable.
    useMemorySession = true;
  }
}

async function forgetBrowserSession(retired: string) {
  if (!retired || retired !== (await browserSession())) return;
  memorySession = "";
  try {
    const storage = bridge()?.storage?.local;
    if (storage) {
      await storage.remove(ACCOUNT_SESSION_KEY);
    } else {
      const shared = localStorage.getItem(ACCOUNT_SESSION_KEY);
      if (shared === retired) localStorage.removeItem(ACCOUNT_SESSION_KEY);
      // A temporary account can coexist with a remembered account in another
      // tab. Leave that account's proof alone and keep this tab signed out.
      if (shared && shared !== retired)
        sessionStorage.setItem(ACCOUNT_SESSION_KEY, "");
      else sessionStorage.removeItem(ACCOUNT_SESSION_KEY);
    }
  } catch {
    useMemorySession = true;
  }
}

export async function engineFetch(
  path: string,
  options: RequestInit = {},
): Promise<Response> {
  const beginsAccount =
    options.method === "POST" &&
    /^\/api\/security\/account\/(login|signup|google|recover|local)$/.test(
      path,
    );
  const send = () => sendRequest(path, options, beginsAccount);
  // Simultaneous first sign-ins in two tabs must agree on their browser session.
  if (beginsAccount && typeof navigator !== "undefined" && navigator.locks)
    return await navigator.locks.request(ACCOUNT_SESSION_KEY, send);
  return send();
}

async function sendRequest(
  path: string,
  options: RequestInit,
  beginsAccount: boolean,
): Promise<Response> {
  if (!path.startsWith("/api/"))
    throw new Error("Unrecognized engine request.");
  const session = await browserSession();
  const headers = new Headers(options.headers);
  if (
    expectedOwner &&
    !path.startsWith("/api/security/") &&
    !headers.has("X-ShortForge-Account")
  )
    headers.set("X-ShortForge-Account", expectedOwner);
  if (session) headers.set(ACCOUNT_SESSION_HEADER, session);
  const response = await fetch(`${prefix()}${path}`, {
    ...options,
    headers,
    redirect: "error",
  });
  let handle = session;
  if (response.ok && beginsAccount) {
    const next = response.headers?.get(ACCOUNT_SESSION_HEADER);
    if (next && /^[A-Za-z0-9_-]{43}$/.test(next)) {
      handle = next;
      await saveBrowserSession(next);
    }
  }
  if (
    handle &&
    response.ok &&
    !inExtension() &&
    !useMemorySession &&
    (beginsAccount ||
      path === "/api/security/account" ||
      path === "/api/security/account/password")
  ) {
    try {
      const status = await response.clone().json();
      // The browser can persist only its own opaque handle. Supabase tokens stay in the engine.
      if (
        (status.user || status.local_authenticated || status.recovery) &&
        (await browserSession()) === handle
      ) {
        if (status.remembered) {
          localStorage.setItem(ACCOUNT_SESSION_KEY, handle);
          sessionStorage.removeItem(ACCOUNT_SESSION_KEY);
        } else {
          sessionStorage.setItem(ACCOUNT_SESSION_KEY, handle);
          if (
            localStorage.getItem(ACCOUNT_SESSION_KEY) === handle ||
            localStorage.getItem(ACCOUNT_SESSION_KEY) === session
          )
            localStorage.removeItem(ACCOUNT_SESSION_KEY);
        }
      }
    } catch {
      // Private browsing or blocked storage can keep the current tab signed in.
    }
  }
  if (response.ok && path === "/api/security/account/logout")
    await forgetBrowserSession(session);
  if (
    (response.status === 403 || (session && response.status === 401)) &&
    !path.startsWith("/api/security/account") &&
    typeof window !== "undefined"
  )
    window.dispatchEvent(new Event("shortforge-account-check"));
  return response;
}

export async function connectScout(): Promise<void> {
  const runtime = bridge()?.runtime;
  if (!runtime?.sendMessage)
    throw new Error(
      "Open this dashboard in Chrome with Scout installed, then try again.",
    );
  const response = await engineFetch("/api/security/account/scout-session", {
    method: "POST",
  });
  const result = await response.json();
  if (!response.ok)
    throw new Error(result.detail || "Scout could not connect.");
  // A migrated unpacked installation and a published store installation have
  // different IDs. Each receives only the session bound to its own origin.
  for (const grant of [result, ...(result.alternates ?? [])]) {
    try {
      const reply = await runtime.sendMessage(grant.extension_id, {
        type: "shortforge-account-session",
        session: grant.session,
        owner: result.account_id,
      });
      if (reply?.connected) return;
    } catch {
      // This edition of Scout is not installed in the current Chrome profile.
    }
  }
  throw new Error(
    "Open ShortForge Scout in Chrome, then choose Connect Scout again.",
  );
}
