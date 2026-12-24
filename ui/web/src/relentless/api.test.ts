import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { ApiError, isUnauthorized, logout } from "./api.ts";

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});
const answer = (status: number, body: string | null = null) => {
  globalThis.fetch = async () => new Response(body, { status });
};

test("sign-out is done only on 204", async () => {
  answer(204);
  await logout("t");
});

test("a 200 on sign-out is not a confirmation", async () => {
  answer(200, "<html>ok</html>");
  await assert.rejects(logout("t"), (e) => e instanceof ApiError && e.status === 200 && !isUnauthorized(e));
});

test("a 401 on sign-out reads as a session that is already over", async () => {
  answer(401, JSON.stringify({ error: "unauthorized", message: "Sign in again." }));
  await assert.rejects(logout("t"), isUnauthorized);
});

test("a 503 on sign-out is a failure, not a sign-out", async () => {
  answer(503, "busy");
  await assert.rejects(logout("t"), (e) => e instanceof ApiError && e.status === 503 && !isUnauthorized(e));
});
