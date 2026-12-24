// Keeps the board current: one load on start, a refetch whenever the server announces a new version,
// a poll every minute while the event stream is open, and a faster poll while it is down, so a change still
// reaches the screen well inside a minute when the stream is lost.
import { useCallback, useEffect, useRef, useState } from "react";
import { getBoard, isUnauthorized, subscribe } from "./api.ts";
import { pollDue } from "./logic.ts";
import type { Board } from "./types.ts";


/** How often the hook looks at the clock. A due round starts at most this late. */
const TICK_MS = 5_000;

export type BoardState = {
  board: Board | null;
  /** The first load failed and there is nothing to show. */
  failed: boolean;
  /** A later refresh failed; the board on screen is the last good one. */
  refreshFailed: boolean;
  /** The event stream is open. */
  live: boolean;
  /** A clock that ticks with every poll, for "5 min ago" texts and the stale check. */
  now: number;
  reload: () => void;
};

export function useBoard(onUnauthorized: () => void): BoardState {
  const [board, setBoard] = useState<Board | null>(null);
  const [failed, setFailed] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [live, setLive] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const version = useRef<string | undefined>(undefined);
  const busy = useRef(false);
  const again = useRef(false);
  const open = useRef(false);
  const lastLoad = useRef(0);
  const unauthorized = useRef(onUnauthorized);
  unauthorized.current = onUnauthorized;

  const load = useCallback(async () => {
    // One request at a time; a change that lands meanwhile asks for one more round.
    if (busy.current) {
      again.current = true;
      return;
    }
    busy.current = true;
    lastLoad.current = Date.now();
    try {
      const next = await getBoard(version.current);
      if (next) {
        version.current = next.version;
        setBoard(next);
      }
      setFailed(false);
      setRefreshFailed(false);
    } catch (e) {
      if (isUnauthorized(e)) unauthorized.current();
      else if (version.current === undefined) setFailed(true);
      else setRefreshFailed(true);
    } finally {
      busy.current = false;
      setNow(Date.now());
      if (again.current) {
        again.current = false;
        void load();
      }
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      if (pollDue(open.current, Date.now() - lastLoad.current)) void load();
    }, TICK_MS);
    const stop = subscribe(
      (v) => {
        if (v !== version.current) void load();
      },
      (isOpen) => {
        const dropped = open.current && !isOpen;
        open.current = isOpen;
        setLive(isOpen);
        // A change announced while the stream was going down would be missed; ask once right away.
        if (dropped) void load();
      },
    );
    const onVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      stop();
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [load]);

  return { board, failed, refreshFailed, live, now, reload: () => void load() };
}
