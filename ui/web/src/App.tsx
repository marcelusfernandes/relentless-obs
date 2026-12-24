// One shell, three pages. The address after `#` says which page, which milestone and which issue is open.
import { useCallback, useEffect, useRef, useState } from "react";
import { Analytics01Icon, CubeIcon, InboxIcon, Layers01Icon } from "@hugeicons/core-free-icons";
import { AppShell, useWorkArea, type ShellGroup, type ShellNavItem } from "@/components/ui/app-shell";
import { getMe, isUnauthorized, loginUrl, logout } from "@/relentless/api.ts";
import { DashboardPage } from "@/relentless/dashboard.tsx";
import { BoardPage } from "@/relentless/board.tsx";
import { IssuePanel } from "@/relentless/issue-panel.tsx";
import { formatRoute, needsDecision, parseRoute, type Route } from "@/relentless/logic.ts";
import { Account, LoginPage, MilestonesPage, SignOutPage } from "@/relentless/pages.tsx";
import { usePanelNeverEmpty, useShellFit, useShellRoom } from "@/relentless/shell-fit.ts";
import { t } from "@/relentless/strings.ts";
import { css, loginCss } from "@/relentless/styles.ts";
import type { Me } from "@/relentless/types.ts";
import { useBoard } from "@/relentless/use-board.ts";
import { useComments } from "@/relentless/use-comments.ts";

// "leaving": a sign-out is on its way. "stuck": it was not confirmed, so the session may still be open.
type Session = { status: "loading" } | { status: "anonymous" } | { status: "failed" } | { status: "ready"; me: Me } | { status: "leaving" } | { status: "stuck" };

function useRoute(): [Route, (next: Route) => void] {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onHash = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const go = useCallback((next: Route) => {
    const hash = formatRoute(next);
    if (window.location.hash !== hash) window.location.hash = hash;
    else setRoute(next);
  }, []);
  return [route, go];
}

export function App() {
  const [session, setSession] = useState<Session>({ status: "loading" });
  const check = useCallback(() => {
    setSession({ status: "loading" });
    getMe()
      .then((me) => setSession({ status: "ready", me }))
      .catch((e: unknown) => setSession({ status: isUnauthorized(e) ? "anonymous" : "failed" }));
  }, []);
  useEffect(check, [check]);
  const signedOut = useCallback(() => setSession({ status: "anonymous" }), []);
  // Signing out takes the data off the screen at once, and says "signed out" only when the service confirmed it
  // (or says the session is already over). Anything else may have left the session open: the page says so and
  // offers another try, with the token read again, since a stale one is a reason for the refusal.
  const signOut = useCallback((csrfToken?: string) => {
    setSession({ status: "leaving" });
    (csrfToken === undefined ? getMe().then((me) => logout(me.csrfToken)) : logout(csrfToken))
      .then(() => setSession({ status: "anonymous" }))
      .catch((e: unknown) => setSession({ status: isUnauthorized(e) ? "anonymous" : "stuck" }));
  }, []);

  if (session.status === "loading") return null;
  if (session.status === "leaving" || session.status === "stuck")
    return (
      <>
        <style href="rl-login" precedence="default">
          {loginCss}
        </style>
        <SignOutPage failed={session.status === "stuck"} onRetry={() => signOut()} />
      </>
    );
  if (session.status !== "ready")
    return (
      <>
        <style href="rl-login" precedence="default">
          {loginCss}
        </style>
        <LoginPage href={loginUrl} failed={session.status === "failed"} onRetry={check} />
      </>
    );
  return <Signed me={session.me} onSignedOut={signedOut} onSignOut={() => signOut(session.me.csrfToken)} />;
}

function Signed({ me, onSignedOut, onSignOut }: { me: Me; onSignedOut: () => void; onSignOut: () => void }) {
  const [route, go] = useRoute();
  const state = useBoard(onSignedOut);
  // Comments being written and sent, by issue. Kept here so they outlive the panel; they go when the person signs out or reloads.
  const comments = useComments(me.csrfToken, onSignedOut);
  const { board } = state;
  const milestones = board?.milestones ?? [];
  const openMilestones = milestones.filter((m) => m.state === "open");
  const issue = route.issue === null ? undefined : board?.issues.find((i) => i.number === route.issue);

  const ws = useWorkArea({
    tabs: [
      {
        id: "issue",
        title: route.issue === null ? t.issue : `#${route.issue}${issue ? ` ${issue.title}` : ""}`,
        icon: InboxIcon,
        content: (
          <IssuePanel csrfToken={me.csrfToken} number={route.issue} stamp={issue?.updatedAt} milestones={milestones} now={state.now} onUnauthorized={onSignedOut} onClose={() => ws.state.close("p:issue")} comments={comments} />
        ),
      },
    ],
    defaultTabs: ["issue"],
    newTab: false,
  });

  // The panel follows the address: an issue reached by its link opens it, leaving the issue closes it
  const shownIssue = useRef(route.issue);
  useEffect(() => {
    if (shownIssue.current === route.issue) return;
    shownIssue.current = route.issue;
    if (route.issue !== null) ws.show("issue");
    else ws.state.close("p:issue");
  });

  // The shell folds the panel away only while it has the work area. Another page keeps it until the issue's tab is
  // closed: without that the panel would still be open, and empty, on the way back to the board.
  const onBoard = route.page === "board";
  const [held, setHeld] = useState(onBoard);
  useEffect(() => {
    const next = onBoard || ws.state.tabs.length > 0;
    if (next !== held) setHeld(next);
  });

  useShellFit();
  usePanelNeverEmpty(ws.state.tabs.length, ws.state.reset);
  const room = useShellRoom();

  const account = <Account me={me} onSignOut={onSignOut} />;

  const pending = board ? board.issues.filter((i) => !i.isEpic && needsDecision(i)).length : 0;
  const nav: ShellNavItem[] = [
    { label: t.board, icon: Layers01Icon, count: pending || undefined },
    { label: t.milestones, icon: CubeIcon },
    { label: t.dashboard, icon: Analytics01Icon },
  ];
  const groups: ShellGroup[] = [{ label: t.milestones, items: openMilestones.map((m) => ({ label: m.title, icon: CubeIcon })), empty: t.milestonesEmptyTitle }];
  const activeMilestone = route.page === "board" && typeof route.milestone === "number" ? milestones.find((m) => m.number === route.milestone) : undefined;
  const active = route.page === "milestones" ? t.milestones : route.page === "dashboard" ? t.dashboard : (activeMilestone?.title ?? t.board);

  const navigate = (label: string) => {
    // Changing the filter keeps the issue that is open in the panel
    const issue = route.page === "board" ? route.issue : null;
    if (label === t.board) go({ page: "board", issue, milestone: null });
    else if (label === t.milestones) go({ page: "milestones", issue: null, milestone: null });
    else if (label === t.dashboard) go({ page: "dashboard", issue: null, milestone: null });
    else {
      const m = openMilestones.find((x) => x.title === label);
      if (m) go({ page: "board", issue, milestone: m.number });
    }
  };

  const repo = board?.repo ?? me.repo;
  return (
    <AppShell
      className="rl-app"
      active={active}
      nav={nav}
      groups={groups}
      workspace={t.app}
      workspaceMeta={repo}
      sideCards={false}
      onNavigate={navigate}
      workArea={onBoard || held ? ws : undefined}
      panelTitle={t.issue}
      sidebarWidth={room.sidebar}
      panelWidth={room.panel}
      defaultPanelOpen={route.issue !== null}
    >
      <style href="rl-board" precedence="default">
        {css}
      </style>
      {route.page === "milestones" ? (
        <MilestonesPage repo={repo} milestones={milestones} loading={!board && !state.failed} account={account} onOpen={(n) => go({ page: "board", issue: null, milestone: n })} />
      ) : route.page === "dashboard" ? (
        <DashboardPage repo={repo} account={account} onUnauthorized={onSignedOut} lastIngest={board?.lastIngestAt} />
      ) : (
        <BoardPage
          state={state}
          milestone={route.milestone}
          onMilestone={(m) => go({ ...route, page: "board", milestone: m })}
          opened={ws.state.tabs.length > 0 ? route.issue : null}
          onOpen={(n) => {
            go({ page: "board", issue: n, milestone: route.milestone });
            ws.show("issue");
          }}
          account={account}
        />
      )}
    </AppShell>
  );
}
