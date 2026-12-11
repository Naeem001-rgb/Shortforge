import { test as base, expect } from "@playwright/test";

type Fixtures = { signedInBrowser: boolean; prepareBrowser: void };

export const test = base.extend<Fixtures, { workspaceSession: string }>({
  signedInBrowser: [true, { option: true }],
  workspaceSession: [
    async ({ playwright }, use, worker) => {
      const baseURL = worker.project.use.baseURL!;
      const api = await playwright.request.newContext({
        baseURL,
        extraHTTPHeaders: { Origin: baseURL },
      });
      try {
        const response = await api.post("/api/security/account/local", {
          data: { password: "shortforge-browser-test" },
        });
        expect(response.ok()).toBe(true);
        await use(response.headers()["x-shortforge-session"]);
      } finally {
        await api.dispose();
      }
    },
    { scope: "worker" },
  ],
  prepareBrowser: [
    async ({ context, signedInBrowser, workspaceSession, baseURL }, use) => {
      if (signedInBrowser) {
        await context.addInitScript(
          ({ origin, session }) => {
            if (location.origin === origin)
              localStorage.setItem("shortforge-browser-session", session);
          },
          { origin: baseURL!, session: workspaceSession },
        );
      }
      await use();
    },
    { auto: true },
  ],
  request: async ({ playwright, baseURL, workspaceSession }, use) => {
    const api = await playwright.request.newContext({
      baseURL,
      extraHTTPHeaders: {
        Origin: baseURL!,
        "X-ShortForge-Session": workspaceSession,
      },
    });
    try {
      await use(api);
    } finally {
      await api.dispose();
    }
  },
});
export { expect };
