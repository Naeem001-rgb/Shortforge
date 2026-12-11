import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { bindLibraryLink, DESKTOP_URL } from "../src/open-library";

test("Scout leaves the original Library click to the OS even with a healthy-looking listener for a different user or workspace", (t) => {
  const local = t.mock.method(globalThis, "fetch", async () =>
    Response.json({
      application: "shortforge",
      status: "ok",
      runtime: { owner_uid: 12345, workspace_id: "different" },
    }),
  );
  const opened = t.mock.fn(() => {
    throw new Error("Scout opened a tab directly");
  });
  Object.assign(globalThis, {
    chrome: { tabs: { query: opened, update: opened, create: opened } },
  });
  t.after(() => Reflect.deleteProperty(globalThis, "chrome"));
  const link = new EventTarget() as HTMLAnchorElement;
  const hint = { hidden: true, textContent: "" } as HTMLElement;
  bindLibraryLink(link, hint, () => {});
  const click = new Event("click", { cancelable: true });
  assert.equal(link.dispatchEvent(click), true);
  assert.equal(click.defaultPrevented, false);
  assert.equal(link.href, DESKTOP_URL);
  assert.equal(local.mock.callCount(), 0);
  assert.equal(opened.mock.callCount(), 0);
  assert.equal(hint.hidden, false);
  assert.match(hint.textContent || "", /install the ShortForge desktop app/);
});

test("the popup is already a fixed desktop link before its JavaScript starts", () => {
  const html = readFileSync(
    new URL("../static/popup.html", import.meta.url),
    "utf8",
  );
  const anchor = html.match(/<a\s+[^>]*id="dashboard"[^>]*>/)?.[0];
  assert.ok(anchor);
  assert.match(anchor, /href="shortforge:\/\/library"/);
  assert.doesNotMatch(anchor, /https?:|target="_blank"/);
});
