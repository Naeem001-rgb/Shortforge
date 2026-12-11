import assert from "node:assert/strict";
import test from "node:test";
import {
  connectScout,
  engineFetch,
  saveBrowserSession,
} from "../../shared/engine-client.ts";

test("Scout receives its own session for the signed-in account", async (t) => {
  const area = {};
  const session = "s".repeat(43);
  const owner = "11111111-1111-4111-8111-111111111111";
  const extension = "a".repeat(32);
  const chrome = {
    storage: {
      local: {
        async get(key) {
          return { [key]: area[key] };
        },
        async set(data) {
          Object.assign(area, data);
        },
        async setAccessLevel({ accessLevel }) {
          assert.equal(accessLevel, "TRUSTED_CONTEXTS");
        },
      },
    },
    runtime: {
      async sendMessage(id, message) {
        assert.equal(id, extension);
        assert.deepEqual(message, {
          type: "shortforge-account-session",
          session,
          owner,
        });
        await saveBrowserSession(message.session, message.owner);
        return { connected: true };
      },
    },
  };
  Object.assign(globalThis, {
    chrome,
    window: new EventTarget(),
    location: { protocol: "http:" },
  });
  t.after(() => {
    delete globalThis.chrome;
    delete globalThis.window;
    delete globalThis.location;
  });
  t.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/security/account/scout-session")
      return Response.json({
        extension_id: extension,
        session,
        account_id: owner,
      });
    assert.equal(path, "http://127.0.0.1:8787/api/clips");
    assert.equal(options.headers.get("X-ShortForge-Session"), session);
    return Response.json({ clips: [] });
  });
  await connectScout();
  assert.equal(area["shortforge-scout-owner"], owner);
  globalThis.location.protocol = "chrome-extension:";
  assert.equal((await engineFetch("/api/clips")).status, 200);
});
