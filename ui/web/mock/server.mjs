// A stand-in for the `ui` service, for local work on the screens. It answers the routes of
// docs/board-ui/api-contract.md from made-up data kept in memory. It talks to nothing: no GitHub, no database.
//
//   node mock/server.mjs                     API only, for `npm run dev` (Vite proxies to it)
//   node mock/server.mjs --static dist       API and the built app on one port
//   node mock/server.mjs --prefix /board     everything under a path prefix
//   node mock/server.mjs --live              one card walks through the states, every 8 seconds
//
// Never deploy this file. The sign-in here is a button that always lets you in.
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize, resolve } from "node:path";
import { randomBytes } from "node:crypto";

const args = process.argv.slice(2);
const opt = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : undefined);
const port = Number(opt("--port") ?? 8787);
const prefix = (opt("--prefix") ?? "").replace(/\/+$/, "");
const staticDir = opt("--static") ? resolve(opt("--static")) : null;
const live = args.includes("--live");

const REPO = "example/demo";
const gh = (path) => `https://github.com/${REPO}/${path}`;
const minutesAgo = (m) => new Date(Date.now() - m * 60_000).toISOString().replace(/\.\d+Z$/, "Z");
const bot = { login: "relentless-cloud[bot]", avatarUrl: null, isBot: true };
const human = { login: "decider", avatarUrl: null, isBot: false };

const milestones = [
  { number: 1, title: "Sample milestone A", description: "Made-up data for local work on the screens.", state: "open", dueOn: "2027-01-15T08:00:00Z", url: gh("milestone/1") },
  { number: 2, title: "Sample milestone B", description: null, state: "open", dueOn: null, url: gh("milestone/2") },
  { number: 3, title: "Sample milestone C (closed)", description: "Closed some time ago.", state: "closed", dueOn: "2026-11-30T08:00:00Z", url: gh("milestone/3") },
];

let nextId = 5000;
const event = (kind, actor, minutes, extra = {}) => ({ id: `${kind === "commented" ? "comment" : "event"}-${nextId++}`, kind, actor, createdAt: minutesAgo(minutes), ...extra });
const comment = (actor, minutes, body, number) => {
  const item = event("commented", actor, minutes, { body });
  return { ...item, url: gh(`issues/${number}#issuecomment-${item.id.slice(8)}`) };
};

const issues = [];
const add = (number, title, labels, extra = {}) => {
  const issue = {
    number,
    title,
    state: labels.includes("state:done") ? "closed" : "open",
    labels,
    milestone: null,
    pr: null,
    createdAt: minutesAgo(60 * 24 * 3 + number),
    updatedAt: minutesAgo(number % 50),
    author: human,
    body: `Made-up issue ${number} for local work.\n\nAcceptance:\n- one\n- two`,
    timeline: [event("labeled", human, 60 * 24 * 3 + number, { label: "state:todo" })],
    ...extra,
  };
  issues.push(issue);
  return issue;
};
const pr = (number, state, ci) => ({ number, state, ci, url: gh(`pull/${number}`) });

add(101, "Sample: validate the input of the export command", ["state:todo", "type:feat"], { milestone: 1 });
add(102, "Sample: a title long enough to wrap onto a second line of the card and then be cut", ["state:todo"], { milestone: 2 });
add(103, "Sample: retry the upload after a timeout", ["state:todo", "type:fix"]);
const walker = add(142, "Sample: the card that moves on its own", ["state:in-progress", "type:fix"], { milestone: 1 });
add(105, "Sample: speed up the nightly report", ["state:in-progress"], { milestone: 1, pr: pr(151, "open", "pending") });
add(106, "Sample: review asked for changes", ["state:review", "review:changes-requested"], { milestone: 1, pr: pr(152, "open", "failure") });
add(107, "Sample: approved and waiting for a human merge", ["state:review", "review:approved", "merge:human"], { milestone: 2, pr: pr(153, "open", "success") });
const pending = add(108, "Sample: the agent asks which storage to use", ["state:blocked", "human:pending"], { milestone: 1 });
pending.timeline.push(
  event("unlabeled", bot, 190, { label: "state:todo" }),
  event("labeled", bot, 190, { label: "state:in-progress" }),
  comment(bot, 125, "I need a decision before I go on.\n\nOption A keeps the files on disk. Option B moves them to object storage.\n<b>This is shown as text, not as HTML.</b>", 108),
  event("unlabeled", bot, 124, { label: "state:in-progress" }),
  event("labeled", bot, 124, { label: "state:blocked" }),
  event("labeled", bot, 124, { label: "human:pending" }),
  event("milestoned", human, 90, { milestoneTitle: "Sample milestone A" }),
);
add(109, "Sample: decided, waiting for the agent to resume", ["state:blocked", "human:decided"]);
add(110, "Sample: merged last week", ["state:done"], { milestone: 1, pr: pr(140, "merged", "success"), updatedAt: minutesAgo(60 * 24 * 6) });
add(111, "Sample: merged yesterday", ["state:done"], { milestone: 2, pr: pr(148, "merged", "success"), updatedAt: minutesAgo(60 * 20) });
add(112, "Sample: an issue with no state label", ["type:feat"]);
add(113, "Sample: an issue with two state labels", ["state:todo", "state:review"]);
add(114, "Sample: an epic is not a card", ["epic"], { milestone: 1 });
add(115, "Sample: closed by hand with a stale state label", ["state:in-progress"], { state: "closed", updatedAt: minutesAgo(60 * 30) });
add(116, "Sample: closed before the first sync wrote its times", ["state:done"], { updatedAt: null });
add(117, "Sample: a state label that is not a column", ["state:paused", "type:feat"]);

const STATES = ["todo", "in-progress", "review", "blocked", "done"];
function shape(issue) {
  // As the service does: a `state:*` value that is not a column does not count, and the same label twice counts once
  const states = [...new Set(issue.labels.filter((l) => l.startsWith("state:")).map((l) => l.slice(6)).filter((v) => STATES.includes(v)))];
  const known = states.length === 1;
  return {
    number: issue.number,
    title: issue.title,
    url: gh(`issues/${issue.number}`),
    state: issue.state,
    // A closed issue is done whatever its labels say (contract, section 4).
    column: issue.state === "closed" ? "done" : known ? states[0] : "none",
    anomaly: issue.state === "closed" || known ? null : states.length === 0 ? "missing-state" : "multiple-states",
    labels: issue.labels,
    isEpic: issue.labels.includes("epic"),
    milestone: issue.milestone,
    pr: issue.pr,
    createdAt: issue.createdAt,
    updatedAt: issue.updatedAt,
  };
}

let version = 1;
let lastIngestAt = minutesAgo(1);
const streams = new Set();
function changed() {
  version += 1;
  lastIngestAt = minutesAgo(0);
  for (const res of streams) res.write(`event: board\ndata: ${JSON.stringify({ version: `v${version}` })}\n\n`);
}

function board() {
  return {
    repo: REPO,
    version: `v${version}`,
    generatedAt: minutesAgo(0),
    lastIngestAt,
    doneWindowDays: 30,
    milestones: milestones.map((m) => ({
      ...m,
      openIssues: issues.filter((i) => i.milestone === m.number && i.state === "open").length,
      closedIssues: issues.filter((i) => i.milestone === m.number && i.state === "closed").length,
    })),
    issues: issues.map(shape),
  };
}

if (live) {
  const walk = ["state:in-progress", "state:review", "state:done", "state:todo"];
  setInterval(() => {
    const was = walker.labels.find((l) => l.startsWith("state:"));
    const next = walk[(walk.indexOf(was) + 1) % walk.length];
    walker.labels = walker.labels.map((l) => (l === was ? next : l));
    walker.state = next === "state:done" ? "closed" : "open";
    walker.updatedAt = minutesAgo(0);
    walker.timeline.push(event("unlabeled", bot, 0, { label: was }), event("labeled", bot, 0, { label: next }));
    changed();
  }, 8000);
}

/* ---------- Sessions: a cookie that only says "signed in", and a CSRF token per session ---------- */
const sessions = new Map();
const cookieOf = (req) => /(?:^|;\s*)rl_mock=([a-f0-9]+)/.exec(req.headers.cookie ?? "")?.[1];
const sessionOf = (req) => sessions.get(cookieOf(req));

const send = (res, status, body, headers = {}) => {
  const text = body === undefined ? "" : JSON.stringify(body);
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...headers });
  res.end(text);
};
const error = (res, status, code, message) => send(res, status, { error: code, ...(message ? { message } : {}) });

// The limits of the service: a body of up to 512 KiB, which has 15 seconds to arrive
const MAX_BODY_BYTES = 512 * 1024;
const BODY_TIMEOUT_MS = 15_000;
const readJson = (req) =>
  new Promise((done, fail) => {
    let size = 0;
    const chunks = [];
    const late = setTimeout(() => fail(Object.assign(new Error("timeout"), { status: 408 })), BODY_TIMEOUT_MS);
    req.on("data", (c) => {
      size += c.length;
      if (size <= MAX_BODY_BYTES) chunks.push(c);
    });
    req.on("end", () => {
      clearTimeout(late);
      if (size > MAX_BODY_BYTES) return fail(new Error("too large"));
      try {
        done(JSON.parse(Buffer.concat(chunks).toString("utf8")));
      } catch (e) {
        fail(e);
      }
    });
    req.on("error", (e) => (clearTimeout(late), fail(e)));
  });

// A request that changes something must come from the page itself (its `Origin` is the address the browser asked,
// which Vite's proxy keeps in `Host`) and carry the session's CSRF token. The service checks in this order too.
const sameOrigin = (req) => {
  try {
    return new URL(req.headers.origin ?? "").host === req.headers.host;
  } catch {
    return false;
  }
};
const mayWrite = (req, session) => sameOrigin(req) && req.headers["x-csrf-token"] === session.csrf;

const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json", ".woff2": "font/woff2" };
async function serveStatic(res, path) {
  if (!staticDir) return error(res, 404, "not_found");
  const file = normalize(join(staticDir, path === "/" ? "index.html" : path));
  if (!file.startsWith(staticDir)) return error(res, 404, "not_found");
  try {
    const data = await readFile(file);
    res.writeHead(200, { "Content-Type": TYPES[extname(file)] ?? "application/octet-stream", "Cache-Control": "no-store" });
    res.end(data);
  } catch {
    error(res, 404, "not_found");
  }
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (prefix && url.pathname === prefix) {
    res.writeHead(308, { Location: `${prefix}/` });
    return res.end();
  }
  if (prefix && !url.pathname.startsWith(`${prefix}/`)) return error(res, 404, "not_found");
  const path = url.pathname.slice(prefix.length);
  const session = sessionOf(req);

  if (path === "/auth/login" && req.method === "GET") {
    const id = randomBytes(16).toString("hex");
    sessions.set(id, { csrf: randomBytes(16).toString("hex") });
    res.writeHead(302, { Location: `${prefix}/`, "Set-Cookie": `rl_mock=${id}; HttpOnly; SameSite=Lax; Path=${prefix || "/"}` });
    return res.end();
  }
  if (path === "/auth/logout" && req.method === "POST") {
    if (!session) return error(res, 401, "unauthorized");
    if (!mayWrite(req, session)) return error(res, 403, "forbidden");
    sessions.delete(cookieOf(req));
    res.writeHead(204, { "Set-Cookie": `rl_mock=; HttpOnly; SameSite=Lax; Path=${prefix || "/"}; Max-Age=0` });
    return res.end();
  }

  if (path.startsWith("/api/")) {
    if (!session) return error(res, 401, "unauthorized");
    if (path === "/api/me" && req.method === "GET") return send(res, 200, { login: human.login, name: "Sample Decider", avatarUrl: null, repo: REPO, csrfToken: session.csrf });
    if (path === "/api/board" && req.method === "GET") {
      const etag = `"v${version}"`;
      const given = (req.headers["if-none-match"] ?? "").replace(/^W\//, "");
      if (given === etag) {
        res.writeHead(304, { ETag: etag, "Cache-Control": "no-store" });
        return res.end();
      }
      return send(res, 200, board(), { ETag: etag });
    }
    if (path === "/api/events" && req.method === "GET") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store", Connection: "keep-alive" });
      res.write(`event: board\ndata: ${JSON.stringify({ version: `v${version}` })}\n\n`);
      streams.add(res);
      const beat = setInterval(() => res.write(": keep-alive\n\n"), 25_000);
      req.on("close", () => {
        clearInterval(beat);
        streams.delete(res);
      });
      return;
    }
    const match = /^\/api\/issues\/([1-9]\d{0,8})(\/comments)?$/.exec(path);
    if (match) {
      const issue = issues.find((i) => i.number === Number(match[1]));
      if (!issue) return error(res, 404, "not_found");
      if (!match[2] && req.method === "GET") return send(res, 200, { ...shape(issue), author: issue.author, body: issue.body, timeline: issue.timeline, timelineTruncated: false });
      if (match[2] && req.method === "POST") {
        if (!mayWrite(req, session)) return error(res, 403, "forbidden");
        let body;
        try {
          body = (await readJson(req)).body;
        } catch (e) {
          return e.status === 408 ? error(res, 408, "timeout") : error(res, 422, "invalid");
        }
        if (typeof body !== "string" || !body.trim() || body.length > 65_536) return error(res, 422, "invalid", "The comment is empty or too long.");
        // A comment and nothing else: no label changes, no run starts.
        const item = comment(human, 0, body, issue.number);
        issue.timeline.push(item);
        issue.updatedAt = item.createdAt;
        changed();
        return send(res, 201, { item });
      }
    }
    return error(res, 404, "not_found");
  }

  if (req.method !== "GET") return error(res, 404, "not_found");
  return serveStatic(res, path);
});

server.listen(port, "127.0.0.1", () => console.log(`mock board service on http://127.0.0.1:${port}${prefix}/ (made-up data${live ? ", live" : ""})`));
