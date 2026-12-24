// The comments of this session (comments.ts), kept above the issue panel: they outlive the panel and the page that
// shows it, and end when the person signs out or reloads.
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { postComment } from "./api.ts";
import { createComments, type Comments } from "./comments.ts";

export function useComments(csrfToken: string, onUnauthorized: () => void): Comments {
  const token = useRef(csrfToken);
  token.current = csrfToken;
  const out = useRef(onUnauthorized);
  out.current = onUnauthorized;
  // An answer that comes after the person signed out must not end the next session
  const alive = useRef(true);
  const [book] = useState(() =>
    createComments(
      (issue, body) => postComment(issue, body, token.current),
      () => {
        if (alive.current) out.current();
      },
    ),
  );
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      book.stop();
    };
  }, [book]);
  useSyncExternalStore(book.subscribe, book.version);
  return book;
}
