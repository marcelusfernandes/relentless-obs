// Comments being written and sent, by issue. No DOM and no React, so it runs under `node --test`.
//
// Everything about a comment belongs to the issue it was written for: the words in the box, the send that is on its
// way, its error, its "Comment posted" and the comment itself until the issue's history brings it. The panel only
// shows what is here for the issue it has open. So an answer that comes back after the person moved on never lands
// on another issue, and a panel drawn again finds the send still running and cannot start it a second time.
import { ApiError, isUnauthorized } from "./api.ts";
import type { TimelineItem } from "./types.ts";

export type CommentState = {
  /** What is in the box */
  draft: string;
  /** A send is on its way: the box is locked and a second send does nothing */
  sending: boolean;
  /** Why the last send did not go through – "forbidden" when the service refused the request (403) */
  error: "forbidden" | "failed" | null;
  /** The last send went through a moment ago */
  posted: boolean;
  /** Comments posted from here that the issue's history has not brought yet */
  added: TimelineItem[];
};

export type Comments = {
  of: (issue: number) => CommentState;
  write: (issue: number, text: string) => void;
  send: (issue: number) => Promise<void>;
  /** The issue's history was read again: what it now holds is no longer kept here */
  seen: (issue: number, ids: ReadonlySet<string>) => void;
  subscribe: (listener: () => void) => () => void;
  /** Changes with every change, for useSyncExternalStore */
  version: () => number;
  /** Ends the timers – the session is over */
  stop: () => void;
};

const NONE: CommentState = Object.freeze({ draft: "", sending: false, error: null, posted: false, added: [] });

/** How long "Comment posted" stays under the box, in milliseconds */
export const POSTED_FOR = 4000;

export function createComments(post: (issue: number, body: string) => Promise<TimelineItem>, onUnauthorized: () => void, postedFor = POSTED_FOR): Comments {
  const entries = new Map<number, CommentState>();
  const timers = new Map<number, ReturnType<typeof setTimeout>>();
  const listeners = new Set<() => void>();
  let version = 0;

  const of = (issue: number): CommentState => entries.get(issue) ?? NONE;
  const put = (issue: number, patch: Partial<CommentState>) => {
    const next = { ...of(issue), ...patch };
    if (!next.draft && !next.sending && !next.error && !next.posted && next.added.length === 0) entries.delete(issue);
    else entries.set(issue, next);
    version += 1;
    for (const listener of [...listeners]) listener();
  };
  const unpost = (issue: number) => {
    clearTimeout(timers.get(issue));
    timers.delete(issue);
  };

  return {
    of,
    write(issue, text) {
      // The words on their way are the ones in the box until the answer comes
      if (of(issue).sending) return;
      unpost(issue);
      put(issue, { draft: text, posted: false });
    },
    async send(issue) {
      const body = of(issue).draft.trim();
      if (!body || of(issue).sending) return;
      unpost(issue);
      put(issue, { sending: true, error: null, posted: false });
      try {
        const item = await post(issue, body);
        const added = of(issue).added;
        put(issue, { sending: false, draft: "", posted: true, added: added.some((x) => x.id === item.id) ? added : [...added, item] });
        timers.set(
          issue,
          setTimeout(() => {
            timers.delete(issue);
            put(issue, { posted: false });
          }, postedFor),
        );
      } catch (e) {
        // The words stay in the box, for another try
        if (isUnauthorized(e)) {
          put(issue, { sending: false });
          onUnauthorized();
        } else put(issue, { sending: false, error: e instanceof ApiError && e.status === 403 ? "forbidden" : "failed" });
      }
    },
    seen(issue, ids) {
      const added = of(issue).added;
      if (added.some((x) => ids.has(x.id))) put(issue, { added: added.filter((x) => !ids.has(x.id)) });
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    version: () => version,
    stop() {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    },
  };
}
