/*
 * The panel of one issue. It opens over the board from the right (the shell's work area as a drawer): what it is, where it stands, its whole history in one list
 * (label changes and comments, oldest first) and a box to comment.
 * What is typed in the box waits for its issue (in memory, until it is sent or the person signs out), so another card
 * or Escape never drops it.
 * The activity list and the reply box follow the issue view of the affectUI `kanban` screen.
 * Text from GitHub is always drawn as text – never as HTML.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Alert02Icon, ArrowUp02Icon, GitPullRequestIcon, LinkSquare02Icon, Refresh01Icon, Tick02Icon } from "@hugeicons/core-free-icons";
import { Badge } from "@/components/ui/badge-clean";
import { Button } from "@/components/ui/button-clean";
import { EmptyState, Icon, Loading, Skeleton } from "@/components/ui/app-shell";
import { ApiError, getIssue, isUnauthorized, postComment } from "./api.ts";
import { markersOf, needsDecision, otherLabels, relativeTime, safeGitHubUrl } from "./logic.ts";
import { AnomalyBadge, Avatar, Marker, StateMark } from "./marks.tsx";
import { ciText, columnLabel, eventText, prStateText, t } from "./strings.ts";
import type { IssueDetail, Me, Milestone, TimelineItem } from "./types.ts";

const MAX_COMMENT = 65_536;

/** A link that opens GitHub in a new tab – or plain text when the address is not GitHub's. */
const GitHubLink = ({ url, children, className }: { url: string | null | undefined; children: ReactNode; className?: string }) => {
  const safe = safeGitHubUrl(url);
  return safe ? (
    <a className={className} href={safe} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ) : (
    <span className={className}>{children}</span>
  );
};

const Who = ({ item }: { item: TimelineItem }) => (
  <>
    <b>{item.actor.login}</b>
    {item.actor.isBot && <span className="rl-log__bot">{t.bot}</span>}
  </>
);

function Entry({ item, now }: { item: TimelineItem; now: number }) {
  const when = (
    <time dateTime={item.createdAt} title={item.createdAt}>
      {relativeTime(item.createdAt, now)}
    </time>
  );
  if (item.kind === "commented")
    return (
      <li className="rl-log__comment">
        <span className="rl-log__who">
          <Avatar login={item.actor.login} />
          <Who item={item} />
          {when}
        </span>
        <p>{item.body}</p>
      </li>
    );
  return (
    <li className="rl-log__event">
      <Avatar login={item.actor.login} />
      <span>
        <Who item={item} /> {eventText[item.kind]}
        {(item.kind === "labeled" || item.kind === "unlabeled") && item.label && <code>{item.label}</code>}
        {(item.kind === "milestoned" || item.kind === "demilestoned") && item.milestoneTitle && <em> {item.milestoneTitle}</em>} · {when}
      </span>
    </li>
  );
}

export type IssuePanelProps = {
  /** The issue to show – nothing is open without it */
  number: number | null;
  /** Changes when the board saw the issue change – the panel then reads it again */
  stamp: string | undefined;
  me: Me;
  milestones: Milestone[];
  now: number;
  onUnauthorized: () => void;
  /** Escape asks to close the panel */
  onClose: () => void;
  /** Comments not sent yet, by issue number. The caller keeps the map, so it outlives the panel and ends with the session. */
  drafts: Map<number, string>;
};

/** How long "Comment posted" stays under the box, in milliseconds */
const POSTED_FOR = 4000;

export function IssuePanel({ number, stamp, me, milestones, now, onUnauthorized, onClose, drafts }: IssuePanelProps) {
  const [issue, setIssue] = useState<IssueDetail | null>(null);
  const [error, setError] = useState<"gone" | "failed" | null>(null);
  const [round, setRound] = useState(0);
  const [long, setLong] = useState(false);
  const [draft, setDraftText] = useState(() => (number === null ? "" : (drafts.get(number) ?? "")));
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [posted, setPosted] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  const unauthorized = useRef(onUnauthorized);
  unauthorized.current = onUnauthorized;

  // Another issue: start clean. The draft belongs to the issue it was written for, and waits there.
  useEffect(() => {
    setIssue(null);
    setError(null);
    setLong(false);
    setDraftText(number === null ? "" : (drafts.get(number) ?? ""));
    setSendError(null);
    setPosted(false);
  }, [number, drafts]);
  const setDraft = (issueNumber: number, text: string) => {
    if (text.trim()) drafts.set(issueNumber, text);
    else drafts.delete(issueNumber);
    setDraftText(text);
  };
  useEffect(() => {
    if (!posted) return;
    const timer = window.setTimeout(() => setPosted(false), POSTED_FOR);
    return () => window.clearTimeout(timer);
  }, [posted]);
  // The send button goes off once the box is empty, which drops the keyboard focus on the page. Take it back to the box,
  // and only then show the end of the history: moving the focus stops a scroll that is on its way.
  const box = useRef<HTMLTextAreaElement>(null);
  const wasSending = useRef(false);
  const showEnd = useRef(false);
  useEffect(() => {
    if (wasSending.current && !sending) {
      const at = document.activeElement;
      if (!at || at === document.body || (at as HTMLButtonElement).disabled) box.current?.focus({ preventScroll: true });
      if (showEnd.current) {
        const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        end.current?.scrollIntoView({ block: "end", behavior: calm ? "auto" : "smooth" });
      }
      showEnd.current = false;
    }
    wasSending.current = sending;
  }, [sending]);

  useEffect(() => {
    if (number === null) return;
    const abort = new AbortController();
    getIssue(number, abort.signal)
      .then((next) => {
        setIssue(next);
        setError(null);
      })
      .catch((e: unknown) => {
        if (abort.signal.aborted) return;
        if (isUnauthorized(e)) unauthorized.current();
        // A failed refresh keeps the issue on screen; only a failed first read shows the error.
        else setError((was) => (e instanceof ApiError && e.status === 404 ? "gone" : (was ?? "failed")));
      });
    return () => abort.abort();
  }, [number, stamp, round]);

  // Escape closes the panel, at every width (on narrow screens the shell does it). Words in the comment box are kept.
  // An open menu takes the key first (the Popover catches it before it gets here).
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    if (number === null) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) close.current();
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [number]);

  if (number === null)
    return (
      <div className="rl-panel rl-panel--empty">
        <EmptyState bare title={t.nothingOpenTitle} text={t.nothingOpenText} />
      </div>
    );

  if (!issue || issue.number !== number) {
    if (error)
      return (
        <div className="rl-panel rl-panel--empty">
          <EmptyState
            bare
            icon={Refresh01Icon}
            title={t.issueFailedTitle}
            text={error === "gone" ? t.issueGoneText : t.issueFailedText}
            action={
              error === "failed" ? (
                <Button variant="secondary" size="sm" onClick={() => (setError(null), setRound((r) => r + 1))}>
                  {t.retry}
                </Button>
              ) : undefined
            }
          />
        </div>
      );
    return (
      <Loading label={`Loading issue #${number}`} className="rl-panel">
        <Skeleton width={64} height={10} />
        <Skeleton width="80%" height={18} />
        <Skeleton width="100%" height={10} />
        <Skeleton width="92%" height={10} />
        <Skeleton width="60%" height={10} />
      </Loading>
    );
  }

  const send = async () => {
    const body = draft.trim();
    if (!body || sending) return;
    setSending(true);
    setSendError(null);
    setPosted(false);
    try {
      const item = await postComment(issue.number, body, me.csrfToken);
      setIssue((was) => (was && was.number === issue.number && !was.timeline.some((x) => x.id === item.id) ? { ...was, timeline: [...was.timeline, item] } : was));
      setDraft(issue.number, "");
      setPosted(true);
      showEnd.current = true;
    } catch (e) {
      if (isUnauthorized(e)) unauthorized.current();
      else setSendError(e instanceof ApiError && e.status === 403 ? t.sessionExpired : t.commentFailed);
    } finally {
      setSending(false);
    }
  };

  const markers = markersOf(issue.labels);
  const labels = otherLabels(issue.labels);
  const milestone = milestones.find((m) => m.number === issue.milestone);
  const body = issue.body?.trim() ?? "";

  return (
    <div className="rl-panel" aria-label={`${t.issue} #${issue.number}`}>
      <header className="rl-panel__head">
        <span className="rl-panel__id">
          <StateMark column={issue.column} />
          {columnLabel[issue.column]} · #{issue.number}
        </span>
        <GitHubLink url={issue.url} className="rl-panel__link">
          {t.openOnGitHub}
          <Icon icon={LinkSquare02Icon} size={13} />
        </GitHubLink>
      </header>
      <h2 className="rl-panel__title">{issue.title}</h2>
      {(markers.length > 0 || issue.anomaly || issue.state === "closed") && (
        <span className="rl-panel__marks">
          {issue.state === "closed" && <Badge tone="neutral">{t.closed}</Badge>}
          {issue.anomaly && <AnomalyBadge anomaly={issue.anomaly} />}
          {markers.map((m) => (
            <Marker key={m} label={m} />
          ))}
        </span>
      )}

      <dl className="rl-panel__facts">
        <div>
          <dt>{t.milestone}</dt>
          <dd>{milestone ? milestone.title : t.none}</dd>
        </div>
        <div>
          <dt>{t.pullRequest}</dt>
          <dd>
            {issue.pr ? (
              <GitHubLink url={issue.pr.url} className="rl-panel__pr">
                <Icon icon={GitPullRequestIcon} size={13} />#{issue.pr.number} {prStateText[issue.pr.state]} · {ciText[issue.pr.ci]}
              </GitHubLink>
            ) : (
              t.none
            )}
          </dd>
        </div>
        <div>
          <dt>{t.author}</dt>
          <dd>
            {issue.author.login} · {relativeTime(issue.createdAt, now)}
          </dd>
        </div>
        {labels.length > 0 && (
          <div>
            <dt>{t.labels}</dt>
            <dd className="rl-panel__labels">
              {labels.map((l) => (
                <span key={l} className="rl-label" title={l}>
                  {l}
                </span>
              ))}
            </dd>
          </div>
        )}
      </dl>

      <section className="rl-panel__section" aria-label={t.description}>
        <h3>{t.description}</h3>
        {body ? (
          <>
            <p className="rl-panel__body" data-long={long || undefined}>
              {body}
            </p>
            {(body.length > 600 || body.split("\n").length > 10) && (
              <button type="button" className="rl-panel__more" aria-expanded={long} onClick={() => setLong((v) => !v)}>
                {long ? t.showLess : t.showMore}
              </button>
            )}
          </>
        ) : (
          <p className="rl-panel__body" data-empty="">
            {t.noDescription}
          </p>
        )}
      </section>

      <section className="rl-panel__section" aria-label={t.activity}>
        <h3>{t.activity}</h3>
        <ol className="rl-log">
          {issue.timeline.map((item) => (
            <Entry key={item.id} item={item} now={now} />
          ))}
        </ol>
        {/* The server reads the history from the start and stops after a fixed number of pages, so what is cut is the end. */}
        {issue.timelineTruncated && (
          <p className="rl-panel__hint" data-after-log="">
            <GitHubLink url={issue.url}>{t.timelineTruncated}</GitHubLink>
          </p>
        )}

        {needsDecision(issue) && (
          <p className="rl-warning" role="note">
            <Icon icon={Alert02Icon} size={15} />
            <span>{t.pendingWarning}</span>
          </p>
        )}
        <div className="rl-reply">
          <textarea
            ref={box}
            value={draft}
            placeholder={t.commentPlaceholder}
            aria-label={t.comment}
            rows={3}
            maxLength={MAX_COMMENT}
            readOnly={sending}
            onChange={(e) => (setPosted(false), setDraft(issue.number, e.target.value))}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
                e.preventDefault();
                void send();
              }
            }}
          />
          <span className="rl-reply__bar">
            <small>{t.commentHint}</small>
            <Button size="sm" loading={sending} disabled={!draft.trim()} iconRight={<Icon icon={ArrowUp02Icon} size={14} />} onClick={() => void send()}>
              {t.comment}
            </Button>
          </span>
        </div>
        {sendError && (
          <p className="rl-reply__error" role="alert">
            {sendError}
          </p>
        )}
        {/* Said inside the panel, next to the box: on narrow screens the panel covers the page and anything shown there */}
        <p className="rl-reply__ok" role="status">
          {posted && (
            <>
              <Icon icon={Tick02Icon} size={14} />
              {t.commentPosted}
            </>
          )}
        </p>
        <div ref={end} />
      </section>
    </div>
  );
}
