import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiError } from "./api.ts";
import { createComments } from "./comments.ts";
import type { TimelineItem } from "./types.ts";

const item = (id: string, body: string): TimelineItem => ({ id, kind: "commented", actor: { login: "alice", avatarUrl: null, isBot: false }, createdAt: "2026-12-24T00:00:00Z", body });

/** A stand-in for the service: every post waits until the test answers it */
function service() {
  const calls: { issue: number; body: string; ok: (id: string) => void; fail: (e: unknown) => void }[] = [];
  const post = (issue: number, body: string) =>
    new Promise<TimelineItem>((ok, fail) => {
      calls.push({ issue, body, ok: (id) => ok(item(id, body)), fail });
    });
  return { calls, post };
}
const settle = () => new Promise((done) => setImmediate(done));

test("the answer of a send stays with its issue: another issue keeps its words and shows no confirmation", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {});
  book.write(205, "kept for later");
  book.write(208, "send this");
  const sent = book.send(208);
  assert.equal(book.of(208).sending, true);
  assert.equal(book.of(205).sending, false);
  calls[0].ok("comment-1");
  await sent;
  assert.deepEqual(calls.map((c) => [c.issue, c.body]), [[208, "send this"]]);
  assert.equal(book.of(205).draft, "kept for later");
  assert.equal(book.of(205).posted, false);
  assert.equal(book.of(208).draft, "");
  assert.equal(book.of(208).posted, true);
  assert.deepEqual(book.of(208).added.map((x) => x.id), ["comment-1"]);
  book.stop();
});

test("a send that is on its way cannot be started again, and its words cannot change", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {});
  book.write(7, "once");
  const first = book.send(7);
  await book.send(7);
  book.write(7, "changed while sending");
  assert.equal(calls.length, 1);
  assert.equal(book.of(7).draft, "once");
  calls[0].ok("comment-2");
  await first;
  assert.equal(book.of(7).sending, false);
  book.stop();
});

test("nothing is sent for an empty box", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {});
  book.write(7, "  \n ");
  await book.send(7);
  assert.equal(calls.length, 0);
});

test("a failed send keeps the words and says why; a refused one (403) is told apart", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {});
  book.write(7, "try me");
  let sent = book.send(7);
  calls[0].fail(new ApiError(502, "github_unavailable"));
  await sent;
  assert.deepEqual([book.of(7).draft, book.of(7).error, book.of(7).posted, book.of(7).sending], ["try me", "failed", false, false]);
  sent = book.send(7);
  assert.equal(book.of(7).error, null);
  calls[1].fail(new ApiError(403, "forbidden"));
  await sent;
  assert.equal(book.of(7).error, "forbidden");
});

test("a send that finds the session over reports it once and keeps the words", async () => {
  const { calls, post } = service();
  let out = 0;
  const book = createComments(post, () => (out += 1));
  book.write(7, "still here");
  const sent = book.send(7);
  calls[0].fail(new ApiError(401, "unauthorized"));
  await sent;
  assert.equal(out, 1);
  assert.deepEqual([book.of(7).draft, book.of(7).error, book.of(7).sending], ["still here", null, false]);
});

test("the confirmation goes away on its own, and at once when the person writes again", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {}, 20);
  book.write(7, "one");
  let sent = book.send(7);
  calls[0].ok("comment-3");
  await sent;
  assert.equal(book.of(7).posted, true);
  await new Promise((done) => setTimeout(done, 40));
  assert.equal(book.of(7).posted, false);
  book.write(7, "two");
  sent = book.send(7);
  calls[1].ok("comment-4");
  await sent;
  assert.equal(book.of(7).posted, true);
  book.write(7, "t");
  assert.equal(book.of(7).posted, false);
  book.stop();
});

test("a posted comment is kept until the issue's history brings it", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {}, 5);
  book.write(7, "hello");
  const sent = book.send(7);
  calls[0].ok("comment-5");
  await sent;
  book.seen(7, new Set(["event-1"]));
  assert.deepEqual(book.of(7).added.map((x) => x.id), ["comment-5"]);
  book.seen(7, new Set(["event-1", "comment-5"]));
  assert.deepEqual(book.of(7).added, []);
  book.stop();
});

test("listeners hear every change and the version moves with it", async () => {
  const { calls, post } = service();
  const book = createComments(post, () => {});
  let heard = 0;
  const off = book.subscribe(() => (heard += 1));
  const v0 = book.version();
  book.write(7, "x");
  assert.equal(heard, 1);
  assert.notEqual(book.version(), v0);
  off();
  book.write(7, "xy");
  assert.equal(heard, 1);
  void calls;
  await settle();
});
