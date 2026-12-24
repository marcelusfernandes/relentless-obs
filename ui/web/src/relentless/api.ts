// Client of the board API (docs/board-ui/api-contract.md).
// Every URL is relative, so the app works at a hostname and under a path prefix alike.
// The browser holds no secret: the session lives in an HttpOnly cookie that scripts cannot read.
import type { ApiErrorBody, Board, IssueDetail, Me, TimelineItem } from "./types.ts";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  constructor(status: number, code: string, message?: string) {
    super(message ?? code);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export const isUnauthorized = (e: unknown): boolean => e instanceof ApiError && e.status === 401;

export const loginUrl = "auth/login";

async function fail(res: Response): Promise<never> {
  let body: ApiErrorBody | null = null;
  try {
    body = (await res.json()) as ApiErrorBody;
  } catch {
    // A proxy error page is not JSON; the status alone tells what happened.
  }
  throw new ApiError(res.status, body?.error ?? `http_${res.status}`, body?.message);
}

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, { credentials: "same-origin", cache: "no-store", redirect: "error", ...init, headers: { Accept: "application/json", ...init.headers } });
  } catch {
    throw new ApiError(0, "network");
  }
  if (!res.ok && res.status !== 304) await fail(res);
  return res;
}

export const getMe = async (): Promise<Me> => (await call("api/me")).json();

/** The board, or `null` when the server says the version the browser holds is still current. */
export async function getBoard(version?: string): Promise<Board | null> {
  const res = await call("api/board", version ? { headers: { "If-None-Match": `"${version}"` } } : {});
  return res.status === 304 ? null : ((await res.json()) as Board);
}

export const getIssue = async (number: number, signal?: AbortSignal): Promise<IssueDetail> => (await call(`api/issues/${number}`, { signal })).json();

export async function postComment(number: number, body: string, csrfToken: string): Promise<TimelineItem> {
  const res = await call(`api/issues/${number}/comments`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: JSON.stringify({ body }),
  });
  return ((await res.json()) as { item: TimelineItem }).item;
}

/** Ends the session. Only `204` says it ended; any other answer, a `200` from a proxy included, is a failure. */
export async function logout(csrfToken: string): Promise<void> {
  const res = await call("auth/logout", { method: "POST", headers: { "X-CSRF-Token": csrfToken } });
  if (res.status !== 204) throw new ApiError(res.status, `http_${res.status}`);
}

/** How long to wait before opening the event stream again after the browser gave up on it. */
const REOPEN_MS = 10_000;

/**
 * Listens for "the board changed". Calls `onVersion` with each version the server announces and `onState` when the
 * stream opens or drops. The poll in `use-board.ts` covers the time without a stream.
 *
 * The browser reconnects on its own when the connection breaks, but gives up for good when the server answers with
 * an error status (a 503 while the service restarts, for one). The stream is then opened again here.
 */
export function subscribe(onVersion: (version: string) => void, onState: (open: boolean) => void): () => void {
  if (typeof EventSource === "undefined") return () => {};
  let source: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  const open = () => {
    if (stopped) return;
    const stream = new EventSource("api/events");
    source = stream;
    stream.addEventListener("open", () => onState(true));
    stream.addEventListener("error", () => {
      onState(false);
      if (stream.readyState === EventSource.CLOSED && !stopped) {
        clearTimeout(timer);
        timer = setTimeout(open, REOPEN_MS);
      }
    });
    stream.addEventListener("board", (e) => {
      try {
        const version = (JSON.parse((e as MessageEvent<string>).data) as { version?: unknown }).version;
        if (typeof version === "string") onVersion(version);
      } catch {
        // A malformed event is ignored; the poll still refreshes the board.
      }
    });
  };
  open();
  return () => {
    stopped = true;
    clearTimeout(timer);
    source?.close();
  };
}

export type Dashboard = { reports?: import("./reports.ts").Reports } & Record<
  "runs" | "prs" | "issues" | "scores" | "resolutionRate" | "totalCost" | "costPerResolution" |
  "ciRework" | "toolErrors" | "turns" | "turnCap", number | null
>;

export async function getDashboard(signal: AbortSignal): Promise<Dashboard> {
  return (await call("api/dashboard", { signal })).json();
}

export async function decideIssue(number: number, csrfToken: string): Promise<void> {
  const res = await call(`api/issues/${number}/decide`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
    body: "{}",
  });
  const result = await res.json();
  if (res.status !== 200 || result?.number !== number || result?.decided !== true) throw new ApiError(res.status, "unconfirmed");
}
