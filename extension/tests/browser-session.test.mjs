import assert from "node:assert/strict";
import test from "node:test";
import { engineFetch } from "../../shared/engine-client.ts";

const account = "/api/security/account";
const header = "X-ShortForge-Session";
const key = "shortforge-browser-session";
const post = { method: "POST" };

function storage() {
  const values = new Map();
  return {
    getItem: (k) => values.get(k) ?? null,
    setItem: (k, v) => values.set(k, v),
    removeItem: (k) => values.delete(k),
    clear: () => values.clear(),
  };
}

test("only opted-in browser handles survive closing the tab, including Google callbacks", async (t) => {
  const tab = storage();
  const persistent = storage();
  // The shared transport runs here without touching a browser profile.
  const props = {
    window: new EventTarget(),
    location: { protocol: "http:" },
    sessionStorage: tab,
    localStorage: persistent,
  };
  const prior = Object.getOwnPropertyDescriptors(globalThis);
  for (const [k, v] of Object.entries(props))
    Object.defineProperty(globalThis, k, { configurable: true, value: v });
  t.after(() => {
    for (const k of Object.keys(props)) {
      if (prior[k]) Object.defineProperty(globalThis, k, prior[k]);
      else delete globalThis[k];
    }
  });
  const temporary = "t".repeat(43),
    remembered = "r".repeat(43),
    other = "b".repeat(43);
  const calls = [];
  let googleCompleted = false;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    calls.push([path, options.headers.get(header)]);
    if (path.endsWith("/login"))
      return Response.json(
        { user: { id: "alice" }, remembered: false },
        { headers: { [header]: temporary } },
      );
    if (path.endsWith("/google"))
      return Response.json(
        {
          url: "https://project.supabase.co/auth/v1/authorize",
          remember_requested: true,
        },
        { headers: { [header]: remembered } },
      );
    if (path.endsWith("/signup"))
      return Response.json(
        { user: { id: "bob" }, remembered: false },
        { headers: { [header]: other } },
      );
    if (path.endsWith("/logout"))
      return Response.json({ user: null, remembered: false });
    if (googleCompleted && options.headers.get(header) === remembered)
      return Response.json({ user: { id: "alice" }, remembered: true });
    return Response.json({ user: null });
  });
  await engineFetch(account + "/login", post);
  assert.equal(tab.getItem(key), temporary);
  assert.equal(persistent.getItem(key), null);
  tab.clear();
  await engineFetch(account);
  assert.deepEqual(calls.at(-1), [account, null]);
  const priorRemembered = "p".repeat(43);
  persistent.setItem(key, priorRemembered);
  await engineFetch(account + "/google", post);
  assert.equal(tab.getItem(key), remembered);
  assert.equal(persistent.getItem(key), priorRemembered);
  tab.clear(); // Cancel Google and reopen the dashboard.
  await engineFetch(account);
  assert.deepEqual(calls.at(-1), [account, priorRemembered]);
  await engineFetch(account + "/google", post);
  googleCompleted = true;
  await engineFetch(account);
  assert.equal(persistent.getItem(key), remembered);
  assert.equal(tab.getItem(key), null);
  tab.clear();
  await engineFetch(account);
  assert.deepEqual(calls.at(-1), [account, remembered]);
  await engineFetch(account + "/signup", post);
  assert.equal(persistent.getItem(key), null);
  assert.equal(tab.getItem(key), other);
  // A different tab has since remembered its own session.
  persistent.setItem(key, remembered);
  await engineFetch(account + "/logout", post);
  assert.equal(persistent.getItem(key), remembered);
  await engineFetch(account);
  assert.deepEqual(calls.at(-1), [account, null]);
  tab.clear();
  await engineFetch(account);
  assert.deepEqual(calls.at(-1), [account, remembered]);
  await engineFetch(account + "/logout", post);
  assert.equal(tab.getItem(key), null);
  assert.equal(persistent.getItem(key), null);
});
