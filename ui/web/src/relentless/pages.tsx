// The smaller pages: Milestones, the Dashboard placeholder, the sign-in page and the account menu in the bar.
import type { ReactNode } from "react";
import { Analytics01Icon, CubeIcon, GithubIcon, Logout01Icon } from "@hugeicons/core-free-icons";
import { Button } from "@/components/ui/button-clean";
import { Dropdown, EmptyState, Icon, Loading, Skeleton } from "@/components/ui/app-shell";
import { initialsOf, safeGitHubUrl } from "./logic.ts";
import { t } from "./strings.ts";
import type { Me, Milestone } from "./types.ts";

/** Who is signed in, at the end of every page's bar – its menu signs out. */
export function Account({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <Dropdown
      align="end"
      header={
        <span className="rl-account__who">
          <small>{t.signedInAs}</small>
          <b>{me.name || me.login}</b>
          {me.name && <span>{me.login}</span>}
        </span>
      }
      items={[{ label: t.signOut, icon: Logout01Icon, onSelect: onSignOut }]}
      trigger={({ open, toggle }) => (
        <button type="button" className="rl-account" aria-haspopup="menu" aria-expanded={open} aria-label={`${t.signedInAs} ${me.login}`} onClick={toggle}>
          {initialsOf(me.login)}
        </button>
      )}
    />
  );
}

export const PageBar = ({ repo, title, children }: { repo: string; title: string; children?: ReactNode }) => (
  <header className="rl-bar">
    <span className="rl-bar__path">
      <span>{repo}</span>
      <i>/</i>
      <b>{title}</b>
    </span>
    <span className="rl-bar__tools">{children}</span>
  </header>
);

const dateOf = (iso: string | null) => (iso && !Number.isNaN(Date.parse(iso)) ? new Date(iso).toISOString().slice(0, 10) : null);

export function MilestonesPage({ repo, milestones, loading, onOpen, account }: { repo: string; milestones: Milestone[]; loading: boolean; onOpen: (number: number) => void; account: ReactNode }) {
  const list = [...milestones].sort((a, b) => Number(a.state === "closed") - Number(b.state === "closed") || (a.dueOn ?? "9999").localeCompare(b.dueOn ?? "9999") || a.number - b.number);
  return (
    <div className="rl-page">
      <PageBar repo={repo} title={t.milestones}>
        {account}
      </PageBar>
      {loading ? (
        <Loading label={t.loadingMilestones} className="rl-ms-list">
          {[220, 180, 240].map((w) => (
            <div key={w} className="rl-ms" data-skel="">
              <Skeleton width={w} height={12} />
              <Skeleton width="70%" height={9} />
              <Skeleton width="100%" height={6} />
            </div>
          ))}
        </Loading>
      ) : list.length === 0 ? (
        <div className="rl-fill">
          <EmptyState icon={CubeIcon} title={t.milestonesEmptyTitle} text={t.milestonesEmptyText} />
        </div>
      ) : (
        <ul className="rl-ms-list">
          {list.map((m) => {
            const total = m.openIssues + m.closedIssues;
            const share = total ? Math.round((m.closedIssues / total) * 100) : 0;
            const due = dateOf(m.dueOn);
            const url = safeGitHubUrl(m.url);
            return (
              <li key={m.number} className="rl-ms" data-state={m.state}>
                <span className="rl-ms__head">
                  <b>{m.title}</b>
                  <span>{m.state === "closed" ? t.closed : due ? `${t.due} ${due}` : t.noDueDate}</span>
                </span>
                {m.description && <p>{m.description}</p>}
                <span className="rl-ms__bar" role="img" aria-label={`${share}%`}>
                  <i style={{ width: `${share}%` }} />
                </span>
                <span className="rl-ms__foot">
                  <span>
                    {t.issuesDone(m.closedIssues, total)} · {share}%
                  </span>
                  <span className="rl-ms__links">
                    {url && (
                      <a href={url} target="_blank" rel="noopener noreferrer">
                        {t.openOnGitHub}
                      </a>
                    )}
                    <button type="button" onClick={() => onOpen(m.number)}>
                      {t.showOnBoard}
                    </button>
                  </span>
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export const DashboardPage = ({ repo, account }: { repo: string; account: ReactNode }) => (
  <div className="rl-page">
    <PageBar repo={repo} title={t.dashboard}>
      {account}
    </PageBar>
    <div className="rl-fill">
      <EmptyState icon={Analytics01Icon} title={t.dashboardTitle} text={t.dashboardText} />
    </div>
  </div>
);

/** Shown instead of the app while nobody is signed in. It holds no data: only a link to the sign-in. */
export const LoginPage = ({ href, failed, onRetry }: { href: string; failed: boolean; onRetry: () => void }) => (
  <main className="rl-login">
    <div className="rl-login__card">
      <span className="rl-login__mark" aria-hidden="true">
        R
      </span>
      <h1>{t.loginTitle}</h1>
      <p>{failed ? t.loginFailed : t.loginText}</p>
      {failed ? (
        <Button variant="secondary" onClick={onRetry}>
          {t.retry}
        </Button>
      ) : (
        <Button icon={<Icon icon={GithubIcon} size={16} />} onClick={() => window.location.assign(href)}>
          {t.loginButton}
        </Button>
      )}
    </div>
  </main>
);

/**
 * Shown instead of the app from the moment the person asks to sign out. It holds no data. While the service has not
 * confirmed the sign-out it does not say "signed out": the session may still be open on this browser.
 */
export const SignOutPage = ({ failed, onRetry }: { failed: boolean; onRetry: () => void }) => (
  <main className="rl-login">
    <div className="rl-login__card" role={failed ? "alert" : "status"}>
      <span className="rl-login__mark" aria-hidden="true">
        R
      </span>
      <h1>{failed ? t.signOutFailedTitle : t.signingOut}</h1>
      {failed && (
        <>
          <p>{t.signOutFailedText}</p>
          <Button variant="secondary" onClick={onRetry}>
            {t.retry}
          </Button>
        </>
      )}
    </div>
  </main>
);
