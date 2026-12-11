import test from "node:test";
import assert from "node:assert/strict";
import { installation } from "../../dashboard/src/installation";

test("only distributed pages can offer an explicitly configured Chrome Web Store identity", () => {
  const id = "b".repeat(32);
  const read = (desktop?: string, scout?: string) =>
    installation({
      dataset: {
        shortforgeDesktop: desktop,
        shortforgeScoutId: scout,
      },
    });
  assert.deepEqual(read("1", id), {
    installed: true,
    scoutStoreUrl: "https://chromewebstore.google.com/detail/" + id,
  });
  assert.deepEqual(read(undefined, id), {
    installed: false,
    scoutStoreUrl: null,
  });
  for (const invalid of ["", "invalid", id + "/trailing", "q".repeat(32)])
    assert.deepEqual(read("1", invalid), {
      installed: true,
      scoutStoreUrl: null,
    });
});
