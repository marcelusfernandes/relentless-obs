// affectUI Pro – licensed under https://www.affectui.com/license, not under this project's open-source license. Don't copy it out of this project.
/*
 * The board: one column per state label, cards that move on their own when a label changes on GitHub.
 * Adapted from the affectUI `kanban` screen (bar, columns, cards) and `agent-inbox-board` (a changed card shows its
 * new state in place first, then glides to its new column). Nothing is dragged and nothing here writes a state label:
 * the state of an issue belongs to the agents and to the decision flow.
 */
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { ArrowDown01Icon, CheckListIcon, CubeIcon, FilterIcon, GitPullRequestIcon, Refresh01Icon } from "@hugeicons/core-free-icons";
import { Badge } from "@/components/ui/badge-clean";
import { Button } from "@/components/ui/button-clean";
import { Dropdown, EmptyState, Icon, Loading, Skeleton } from "@/components/ui/app-shell";
import { cardsOf, inColumn, isStale, markersOf, needsDecision, relativeTime, shownColumns, COLUMNS } from "./logic.ts";
import { AnomalyBadge, Marker, StateMark } from "./marks.tsx";
import { ciText, columnLabel, prStateText, t } from "./strings.ts";
import type { ColumnId, Issue, Milestone } from "./types.ts";
import type { BoardState } from "./use-board.ts";

const reduced = () => typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const EASE = "cubic-bezier(0.32, 0.72, 0.24, 1)";
/** How long a changed card shows its new state where it is, before it moves. */
const SETTLE_MS = 900;
/** Room kept between the opened card and the edge of the board, in pixels */
const EDGE = 12;
/** Up to this width of the app the shell shows the panel as a modal drawer over a scrim (its NARROW): nothing to keep clear */
const MODAL_BELOW = 900;
/** With less of the board than this left beside the panel, the bar shows only what it must (styles.ts, data-tight) */
const TIGHT_BELOW = 440;

/** Arrow keys move between the buttons of a tab list and pick the one they land on */
const arrowPick = (e: KeyboardEvent<HTMLElement>) => {
  const keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
  if (!keys.includes(e.key)) return;
  const list = [...e.currentTarget.querySelectorAll<HTMLButtonElement>("button")];
  const at = list.indexOf(document.activeElement as HTMLButtonElement);
  const next = e.key === "Home" ? 0 : e.key === "End" ? list.length - 1 : (at + (e.key === "ArrowLeft" ? -1 : 1) + list.length) % list.length;
  e.preventDefault();
  list[next]?.focus();
  list[next]?.click();
};

const skelCards = [
  [168, 132, 150],
  [184, 144],
  [140, 176, 156],
  [150],
  [172, 128],
];

const SkelCard = ({ w }: { w: number }) => (
  <article className="rl-card" data-skel="">
    <span className="rl-card__title">
      <Skeleton width={13} height={13} radius="50%" />
      <Skeleton width={w} height={10} />
    </span>
    <span className="rl-card__foot">
      <Skeleton width={72} height={8} />
      <Skeleton width={40} height={8} />
    </span>
  </article>
);

export type BoardPageProps = {
  state: BoardState;
  /** The milestone the board is narrowed to */
  milestone: number | "none" | null;
  onMilestone: (milestone: number | "none" | null) => void;
  /** The issue whose panel is open */
  opened: number | null;
  onOpen: (number: number) => void;
  /** Sits at the end of the bar – the account menu */
  account: ReactNode;
};

export function BoardPage({ state, milestone, onMilestone, opened, onOpen, account }: BoardPageProps) {
  const { board, failed, refreshFailed, live, now, reload } = state;
  const [onlyPending, setOnlyPending] = useState(false);
  const loading = !board && !failed;
  const issues = board?.issues ?? [];
  const milestones = board?.milestones ?? [];
  const cards = cardsOf(issues, { milestone, onlyPending });
  const all = cardsOf(issues, { milestone, onlyPending: false });
  const pending = all.filter(needsDecision).length;

  /* ----- A changed card shows its new state in place, then moves to its new column ----- */
  const [placed, setPlaced] = useState<Record<number, ColumnId>>({});
  const columnKey = cards.map((c) => `${c.number}:${c.column}`).join("|");
  useEffect(() => {
    if (!cards.some((c) => placed[c.number] !== c.column) && Object.keys(placed).length === cards.length) return;
    const next = Object.fromEntries(cards.map((c) => [c.number, c.column]));
    const first = !Object.keys(placed).length;
    const timer = window.setTimeout(() => setPlaced(next), reduced() || first ? 0 : SETTLE_MS);
    return () => window.clearTimeout(timer);
  }, [columnKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const placedCards = cards.map((c) => ({ ...c, column: placed[c.number] ?? c.column, target: c.column }));

  // FLIP: remember where every card was, and glide from there after the move
  const root = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<number, HTMLElement>());
  const before = useRef(new Map<number, DOMRect>());
  const placedKey = placedCards.map((c) => `${c.number}:${c.column}`).join("|");
  const lastKey = useRef(placedKey);
  if (root.current && lastKey.current !== placedKey) before.current = new Map([...nodes.current].map(([id, el]) => [id, el.getBoundingClientRect()]));
  useLayoutEffect(() => {
    if (lastKey.current === placedKey) return;
    const firstPaint = lastKey.current === "";
    lastKey.current = placedKey;
    if (reduced() || firstPaint) return;
    for (const [id, el] of nodes.current) {
      const from = before.current.get(id);
      if (!from) {
        el.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: 380, easing: EASE });
        continue;
      }
      const to = el.getBoundingClientRect();
      const dx = from.left - to.left;
      const dy = from.top - to.top;
      if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue;
      el.animate([{ transform: `translate(${dx}px, ${dy}px)`, zIndex: 2 }, { transform: "none", zIndex: 2 }], { duration: 560, easing: EASE });
    }
  }, [placedKey]);

  // The issue opens over the board, from the right. The opened card stays in view: clear of the panel while it slides
  // in or is dragged wider. So does a card the keyboard lands on. Only the board's own scrollers move, never the page.
  // The bar, the filters and the notice step aside by what the panel covers (--rl-cover); the columns run on under it.
  const openedNow = useRef(opened);
  openedNow.current = opened;
  const reveal = useRef<(card: HTMLElement | undefined) => void>(() => {});
  useEffect(() => {
    const app = root.current?.closest<HTMLElement>(".ui-as-app") ?? null;
    /** Where the panel's left edge comes to rest (its box, not where it is mid-slide) – null when it is not over the board */
    const panelEdge = () => {
      const panel = app?.querySelector<HTMLElement>(":scope > .ui-as-panel");
      return app && panel && app.dataset.panel === "open" && app.offsetWidth > MODAL_BELOW ? app.getBoundingClientRect().right - panel.offsetWidth : null;
    };
    const show = (card: HTMLElement | undefined) => {
      const row = card?.closest<HTMLElement>(".rl-columns");
      const list = card?.closest<HTMLElement>(".rl-col__cards");
      if (!card || !row || !list) return;
      const c = card.getBoundingClientRect();
      const r = row.getBoundingClientRect();
      const left = r.left + EDGE;
      const right = Math.min(r.right, panelEdge() ?? r.right) - EDGE;
      // Too little room for the whole card: its start wins
      const dx = c.left < left ? c.left - left : c.right > right ? Math.min(c.right - right, c.left - left) : 0;
      if (Math.abs(dx) >= 1) row.scrollTo({ left: row.scrollLeft + dx, behavior: reduced() || app?.hasAttribute("data-resizing") ? "auto" : "smooth" });
      const l = list.getBoundingClientRect();
      if (c.top < l.top) list.scrollTop -= l.top - c.top;
      else if (c.bottom > l.bottom) list.scrollTop += c.bottom - l.bottom;
    };
    reveal.current = show;
    const keep = () => {
      const el = root.current;
      const edge = panelEdge();
      if (el) {
        const box = el.getBoundingClientRect();
        const cover = edge === null ? 0 : Math.max(0, Math.round(box.right - edge));
        el.style.setProperty("--rl-cover", `${cover}px`);
        el.toggleAttribute("data-tight", cover > 0 && box.width - cover < TIGHT_BELOW);
      }
      // The card the keyboard is on comes first: it must never end up under the panel. Without one, the opened card.
      const at = document.activeElement;
      const focused = at instanceof HTMLElement && at.matches(".rl-card:focus-visible") && el?.contains(at) ? at : undefined;
      show(focused ?? (openedNow.current === null ? undefined : nodes.current.get(openedNow.current)));
    };
    keep();
    if (!root.current) return;
    const watch = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(keep);
    watch?.observe(root.current);
    // The shell says on its own element when the panel opens and how wide it and the sidebar are
    const shell = app && typeof MutationObserver !== "undefined" ? new MutationObserver(keep) : null;
    if (app) shell?.observe(app, { attributes: true, attributeFilter: ["data-panel", "data-collapsed", "style"] });
    return () => {
      watch?.disconnect();
      shell?.disconnect();
    };
  }, [opened]);

  const milestoneOf = (n: number | null): Milestone | undefined => (n === null ? undefined : milestones.find((m) => m.number === n));
  const milestoneName = milestone === null ? t.allMilestones : milestone === "none" ? t.noMilestone : (milestoneOf(milestone)?.title ?? `#${milestone}`);
  const filtered = milestone !== null || onlyPending;
  const columns = loading ? COLUMNS.filter((c) => c !== "none") : shownColumns(placedCards);

  const cardView = (card: Issue & { target: ColumnId }, i: number) => {
    const markers = markersOf(card.labels);
    const ms = milestoneOf(card.milestone);
    return (
      <article
        key={card.number}
        ref={(el) => {
          if (el) nodes.current.set(card.number, el);
          else nodes.current.delete(card.number);
        }}
        className="rl-card"
        style={{ "--i": i } as CSSProperties}
        data-card={card.number}
        data-open={opened === card.number || undefined}
        data-pending={needsDecision(card) || undefined}
        tabIndex={0}
        role="button"
        aria-label={`#${card.number} ${card.title}, ${columnLabel[card.target]}`}
        onClick={() => onOpen(card.number)}
        onFocus={(e) => {
          // The keyboard landed on a card under the panel: it comes out from under it
          if (e.target === e.currentTarget && e.currentTarget.matches(":focus-visible")) reveal.current(e.currentTarget);
        }}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget || (e.key !== "Enter" && e.key !== " ")) return;
          e.preventDefault();
          onOpen(card.number);
        }}
      >
        <b className="rl-card__title">
          {/* The mark shows the state the issue has now – also while the card still waits in its old column */}
          <StateMark column={card.target} />
          <span title={card.title}>{card.title}</span>
        </b>
        {(markers.length > 0 || card.anomaly) && (
          <span className="rl-card__marks">
            {card.anomaly && <AnomalyBadge anomaly={card.anomaly} />}
            {markers.map((m) => (
              <Marker key={m} label={m} />
            ))}
          </span>
        )}
        <span className="rl-card__foot">
          <span className="rl-card__id" title={ms?.title}>
            <span>#{card.number}</span>
            {ms && <span className="rl-card__ms">{ms.title}</span>}
          </span>
          {card.pr && (
            <span className="rl-card__pr" data-ci={card.pr.ci} data-state={card.pr.state} title={t.pullRequestTitle(card.pr.number, prStateText[card.pr.state], ciText[card.pr.ci])}>
              <Icon icon={GitPullRequestIcon} size={13} />
              {card.pr.number}
              <i aria-hidden="true" />
            </span>
          )}
        </span>
      </article>
    );
  };

  return (
    <div ref={root} className="rl-board">
      <header className="rl-bar">
        <span className="rl-bar__path">
          <span>{board?.repo ?? t.app}</span>
          <i>/</i>
          <b>{t.board}</b>
        </span>
        <span className="rl-bar__tools">
          {board && (
            <span className="rl-bar__sync" title={board.lastIngestAt ? t.lastSync(board.lastIngestAt) : t.neverSynced}>
              <Badge tone={live ? "success" : "neutral"} live={live} dot={!live}>
                {live ? t.live : t.polling}
              </Badge>
            </span>
          )}
          <Dropdown
            align="end"
            title={t.milestone}
            className="rl-bar__menu"
            items={[
              { label: t.allMilestones, icon: CheckListIcon, checked: milestone === null, onSelect: () => onMilestone(null) },
              ...milestones
                .filter((m) => m.state === "open" || m.number === milestone)
                .map((m) => ({ label: m.title, icon: CubeIcon, checked: milestone === m.number, onSelect: () => onMilestone(m.number) })),
              { label: t.noMilestone, icon: FilterIcon, checked: milestone === "none", divider: true, onSelect: () => onMilestone("none") },
            ]}
            trigger={({ open, toggle }) => (
              <button type="button" className="rl-tool" aria-expanded={open} data-active={milestone !== null || undefined} onClick={toggle}>
                <Icon icon={CubeIcon} size={15} />
                <span className="rl-tool__clip">{milestoneName}</span>
                <Icon icon={ArrowDown01Icon} size={14} />
              </button>
            )}
          />
          {account}
        </span>
      </header>

      <div className="rl-toolbar">
        <span className="rl-scopes" role="tablist" aria-label={t.issuesScope} onKeyDown={arrowPick}>
          <button type="button" role="tab" aria-selected={!onlyPending} tabIndex={!onlyPending ? 0 : -1} onClick={() => setOnlyPending(false)}>
            {t.allIssues}
            {!loading && <span>{all.length}</span>}
          </button>
          <button type="button" role="tab" aria-selected={onlyPending} tabIndex={onlyPending ? 0 : -1} onClick={() => setOnlyPending(true)}>
            {t.needsDecision}
            {!loading && <span>{pending}</span>}
          </button>
        </span>
      </div>

      {board && (refreshFailed || isStale(board.lastIngestAt, now)) && (
        <p className="rl-notice" role="status">
          <b>{refreshFailed ? t.refreshFailed : t.staleTitle}</b>
          {!refreshFailed && <span>{board.lastIngestAt ? t.staleText(relativeTime(board.lastIngestAt, now)) : t.neverSynced}</span>}
        </p>
      )}

      {failed ? (
        <div className="rl-fill">
          <EmptyState
            icon={Refresh01Icon}
            title={t.loadFailedTitle}
            text={t.loadFailedText}
            action={
              <Button variant="secondary" size="sm" onClick={reload}>
                {t.retry}
              </Button>
            }
          />
        </div>
      ) : !loading && cards.length === 0 ? (
        <div className="rl-fill">
          <EmptyState
            icon={CheckListIcon}
            title={filtered ? t.filterEmptyTitle : t.boardEmptyTitle}
            text={filtered ? t.filterEmptyText : t.boardEmptyText}
            action={
              filtered ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setOnlyPending(false);
                    onMilestone(null);
                  }}
                >
                  {t.clearFilters}
                </Button>
              ) : undefined
            }
          />
        </div>
      ) : (
        <div className="rl-columns">
          {columns.map((column, ci) => {
            const list = inColumn(placedCards, column) as (Issue & { target: ColumnId })[];
            return (
              <section key={column} className="rl-col" data-column={column} aria-label={columnLabel[column]}>
                <header className="rl-col__head">
                  <StateMark column={column} />
                  <span className="rl-col__label">{columnLabel[column]}</span>
                  {!loading && <span className="rl-count">{list.length}</span>}
                </header>
                {loading ? (
                  <Loading label={t.loadingColumn(columnLabel[column])} className="rl-col__cards">
                    {skelCards[ci % skelCards.length].map((w, i) => (
                      <SkelCard key={i} w={w} />
                    ))}
                  </Loading>
                ) : (
                  <div className="rl-col__cards">
                    {list.length === 0 && <p className="rl-col__empty">{t.noIssues}</p>}
                    {list.map(cardView)}
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
