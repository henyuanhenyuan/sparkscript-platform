import assert from "node:assert/strict";
import test from "node:test";
import { api, ApiError, login, setUnauthorizedHandler } from "../src/core/api.ts";

test("unreadable successful responses reject saves instead of reporting success", async (t) => {
  for (const method of Object.keys(api)) {
    await t.test(method, async (t) => {
      t.mock.method(globalThis, "fetch", async () => new Response("<html>proxy error</html>"));
      await assert.rejects(api[method]("/api/scripts/example"), (error) => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 200);
        assert.match(error.message, /无法读取/);
        return true;
      });
    });
  }
});

test("HTTP failures retain their status when the JSON error body is null or a primitive", async (t) => {
  for (const value of [null, 123, "unexpected", { error: { detail: "invalid" } }]) {
    await t.test(JSON.stringify(value), async (t) => {
      t.mock.method(globalThis, "fetch", async () => Response.json(value, { status: 502 }));
      await assert.rejects(api.post("/api/scripts/example", {}), (error) => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 502);
        assert.equal(error.message, "请求失败，请稍后重试");
        return true;
      });
    });
  }
});

test("unauthorized responses notify the session handler but rejected logins do not", async (t) => {
  let notified = 0;
  setUnauthorizedHandler(() => notified++);
  t.after(() => setUnauthorizedHandler(null));
  t.mock.method(globalThis, "fetch", async () => Response.json(null, { status: 401 }));
  await assert.rejects(login("staff@example.test", "incorrect"), ApiError);
  assert.equal(notified, 0);
  await assert.rejects(api.get("/api/scripts/example"), ApiError);
  assert.equal(notified, 1);
});

test("successful JSON and empty 204 responses keep their existing return values", async (t) => {
  const payload = { script: { id: "example", version: 2 } };
  t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  assert.deepEqual(await api.patch("/api/scripts/example", {}), payload);
  globalThis.fetch.mock.mockImplementation(async () => new Response(null, { status: 204 }));
  assert.deepEqual(await api.del("/api/scripts/example"), {});
});

test("an aborted response body propagates cancellation", async (t) => {
  const controller = new AbortController();
  const aborted = new DOMException("Request cancelled", "AbortError");
  t.mock.method(globalThis, "fetch", async () => ({
    ok: true,
    status: 200,
    async json() {
      controller.abort();
      throw aborted;
    },
  }));
  await assert.rejects(api.get("/api/scripts/example", controller.signal), (error) => error === aborted);
});
