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

import { getDashboard, decideIssue } from "./api.ts";
import { canDecide } from "./logic.ts";

test("decision only for an open blocked issue awaiting a human", () => {
  const issue = { state: "open", column: "blocked", labels: ["state:blocked", "human:pending"] } as const;
  const pending = { ...issue, labels: [...issue.labels] };
  assert.equal(canDecide(pending), true);
  assert.equal(canDecide({ ...pending, state: "closed" }), false);
  assert.equal(canDecide({ ...pending, column: "none" }), false);
  assert.equal(canDecide({ ...pending, labels: ["state:blocked"] }), false);
  assert.equal(canDecide({ ...pending, labels: [...pending.labels, "human:decided"] }), false);
});

test("decision targets one issue, sends CSRF and surfaces a stale label", async () => {
  let request: [unknown, RequestInit | undefined] | undefined;
  globalThis.fetch = async (url, init) => {
    request = [url, init];
    return new Response("{}", { status: 409 });
  };
  await assert.rejects(decideIssue(42, "test"), (err) => err instanceof ApiError && err.status === 409);
  assert.equal(request?.[0], "api/issues/42/decide");
  assert.equal(request?.[1]?.method, "POST");
  assert.equal(new Headers(request?.[1]?.headers).get("X-CSRF-Token"), "test");
  assert.equal(request?.[1]?.body, "{}");
});

test("dashboard preserves zero and a missing cost and rejects sign-out", async () => {
  answer(200, '{"runs":0,"costPerResolution":null}');
  const signal = new AbortController().signal;
  assert.deepEqual(await getDashboard(signal), { runs: 0, costPerResolution: null });
  answer(401);
  await assert.rejects(getDashboard(signal), isUnauthorized);
});

test("success must belong to the clicked issue", async () => {
  answer(200, '{"number":108,"decided":true}');
  await decideIssue(108, "test");
  await assert.rejects(decideIssue(109, "test"), (err) => err instanceof ApiError && err.code === "unconfirmed");
});
