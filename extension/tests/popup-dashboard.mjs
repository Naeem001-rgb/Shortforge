// Confirm the built Scout popup preserves the real click for its desktop URL.
// This fixture intercepts the external protocol after the popup's click handler.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { chromium } from "../../dashboard/node_modules/playwright/index.mjs";

const dist = resolve(import.meta.dirname, "../dist");
const types = {
  html: "text/html",
  js: "text/javascript",
  css: "text/css",
  json: "application/json",
  woff2: "font/woff2",
};
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  await page.route("https://scout.test/**", async (route) => {
    const file =
      new URL(route.request().url()).pathname.slice(1) || "popup.html";
    await route.fulfill({
      contentType: types[file.split(".").pop()] || "application/octet-stream",
      body: await readFile(resolve(dist, file)),
    });
  });
  await page.addInitScript(() => {
    globalThis.fixture = { opened: [], healthRequests: 0 };
    globalThis.chrome = {
      runtime: {
        sendMessage: async () => ({ state: undefined }),
        onMessage: { addListener() {} },
      },
      tabs: {
        create: async (opts) => globalThis.fixture.opened.push(opts.url),
      },
      storage: {
        local: { get: async () => ({}), set: async () => {} },
        onChanged: { addListener() {} },
      },
    };
    globalThis.fetch = async () => {
      globalThis.fixture.healthRequests++;
      return Response.json({
        application: "shortforge",
        status: "ok",
        runtime: { owner_uid: 55, workspace_id: "different" },
      });
    };
  });
  await page.goto("https://scout.test/popup.html");
  const link = page.getByLabel("Open ShortForge Library");
  await link.evaluate((anchor) =>
    anchor.addEventListener("click", (event) => {
      globalThis.fixture.activation = [
        anchor.href,
        event.isTrusted,
        event.defaultPrevented,
      ];
      event.preventDefault(); // Don't start the tester's installed app.
    }),
  );
  await link.click();
  assert.deepEqual(await page.evaluate(() => globalThis.fixture), {
    opened: [],
    healthRequests: 0,
    activation: ["shortforge://library", true, false],
  });
  assert.equal(await page.locator("#library-help").isVisible(), true);
  console.log("A user click activates only the installed ShortForge protocol.");
} finally {
  await browser.close();
}
