# Board UI · API contract (cut 1)

Status: **proposed by the delivery lead on 2026-12-23**, not yet reviewed. It is the
interface between the web app in `ui/web` and the `ui` service of this repo.
Either side changes it only through this file.

Revision of 2026-12-23, after the service was written: the closed-issue rule in
section 4, the origin of `pr`, the extra error cases in section 2, the session
notes in section 3 and the choices in section 7.

Second revision of 2026-12-23, after the QA run and the security review of
service commit `3adb5b5`: who may sign in is decided by the numeric account id,
access to the repository is confirmed again while the session lives, the checks
of a `POST` run before its body is read, the limits of the service, the faster
poll while the event stream is down and what a cut timeline leaves out. The
service side of these is in commit `03d0e96`.

Revision of 2026-12-24, after the QA retest: the wording of the `503
github_unavailable` row, and the browser opening the event stream again after
an error answer.

Second revision of 2026-12-24, after the second security review (service commit
`70a5438`): a request that arrives while the confirmation of access is due
waits for it, for up to 20 seconds, and reads nothing before GitHub answers.

Third revision of 2026-12-24, after the independent review, the third security
review and the QA run on `180b2b9` (service side in the commit "Board UI
service: review, security and QA fixes on 180b2b9"): the 20 seconds hold for
every request of the session, the one that started the confirmation included;
the 5 minutes are counted when the failure is known; a failure of the service's
own read token on a comment answers `502` and keeps the session; `updatedAt`
can be `null`; what the web app does with an answer to a sign-out.

The board now includes a delivery dashboard, Markdown issue descriptions
and a one-click human decision. Comments remain a separate action.

## 1. Rules

1. **Same origin.** The web app is served by the same host and path prefix as the
   API. It only uses relative URLs (`api/...`, `auth/...`), so the service may
   live on its own hostname or under a path prefix. Under a prefix the page URL
   must end in a slash: the server redirects `/prefix` to `/prefix/`, or the
   relative URLs resolve one level too high. The page keeps its place in the
   URL fragment (`#/issues/142`), so the server never sees a deep path.
2. **No data without a session.** Every `api/*` request without a valid session
   answers `401`. The static shell (HTML, JS) holds no data and no secret.
3. **Deciders only.** A GitHub account whose numeric id is not on the allowlist
   gets no session (`403` on the callback). The login name is shown and never
   decides: a name can be given up and taken by someone else, the id cannot.
   The account must also be able to read the target repository with its own
   token.
4. **The user's GitHub token never reaches the browser** and is not stored in
   plain text on the host. Reads use the read-only token the host already has.
   Writes use the token of the signed-in user, so GitHub shows the human as the
   author, never a bot.
5. **The server derives the column.** The browser never recomputes it from labels.
6. **The UI never writes a `state:*` label.** Writes are comments and the pending-to-decided transition.
7. JSON, UTF-8, timestamps in ISO 8601 UTC (`2026-12-23T22:10:05Z`).

## 2. Errors

Any non-2xx answer from `api/*` is JSON:

```json
{ "error": "unauthorized", "message": "optional text that is safe to show" }
```

| Status | `error` | When |
|---|---|---|
| 401 | `unauthorized` | No session, or the session expired. Also when GitHub says the user's token expired or was revoked, or the account can no longer read the repository: the session is dropped |
| 403 | `forbidden` | Missing or wrong CSRF token, or a missing or foreign `Origin`, on a `POST` |
| 404 | `not_found` | Issue does not exist in the target repository, or the number is a pull request |
| 408 | `timeout` | The body of a `POST` did not arrive within 15 seconds |
| 422 | `invalid` | Body failed validation: not JSON, empty comment, more than 65536 characters, or a body over 512 KiB |
| 502 | `github_unavailable` | GitHub refused or timed out. This includes GitHub answering 403 to a comment, and GitHub refusing the service's own read token (401, 403 or 5xx) before a comment is posted: the session is kept and the comment was not posted |
| 503 | `github_unavailable` | GitHub has not confirmed the user's access for 5 minutes, or a confirmation that was due did not come back within 20 seconds. The session is kept, and the service asks GitHub again on a later request, at most every 10 seconds |
| 503 | `unavailable` | Database not reachable, service not configured yet, too many open event streams, or too many connections (then with `Retry-After: 5`) |

The order of the checks is fixed. Without a session every `api/*` request
answers `401`, whatever else is wrong with it. A `POST` with a session but a
missing or wrong `Origin` or CSRF token answers `403`. Both are decided before
the body is read, so an oversized body gets `422` only from a signed-in user
with a valid token.

## 3. Session

| Request | Answer |
|---|---|
| `GET auth/login` | `302` to GitHub. Carries a one-time `state`. |
| `GET auth/callback` | Checks `state`, exchanges the code, checks that the token expires, checks the allowlist by account id, checks that the account reads the repository. `302` to the app on success. `403` page otherwise, and no session. |
| `POST auth/logout` | `204`. Clears the session. Needs the CSRF header. `401` without a session, `403` on a wrong `Origin` or CSRF token. |

The session cookie is opaque, `HttpOnly`, `Secure`, `SameSite=Lax`.

The web app counts a sign-out as done only on `204` or `401`. On any other
answer, or none, the session may still be open: the app takes the data off the
screen, says that the sign-out is not confirmed and offers another try, for
which it reads the CSRF token again from `GET api/me`.

The `403` of the callback is a small HTML page with fixed text and a link back
to the app, since the browser arrives there by navigation. A sign-in that fails
because GitHub did not answer gives a `502` page of the same kind.

The callback refuses with `403` in three cases, each with its own fixed text:
the account is not on the allowlist, the sign-in app does not issue expiring
tokens (or the token has under 15 minutes left), or the account cannot read the
board repository.

Sessions live in the memory of the service. A restart signs everyone out, and a
session ends 5 minutes before the user's GitHub token expires. The web app then
shows the sign-in screen again.

While a session lives, the service asks GitHub with the user's own token, at
most once a minute, whether the account still reads the repository. A revoked
token or lost access ends the session at once: the next `api/*` request answers
`401` and an open event stream is closed.

When the last confirmation is a minute old, the session reads nothing until
GitHub answers. The request that finds it so starts one confirmation, and every
request of the same session, that first one included, waits for its answer for
at most 20 seconds in total and then gets `503 github_unavailable` ("GitHub did
not confirm your access. Try again in a minute."). The confirmation goes on in
the background. A request that waited gets `401` when the answer ends the
session, or when the session ended meanwhile (signed out in another tab, access
revoked). So any `api/*` answer can take up to 20 seconds, and the web app sets
no shorter limit of its own: it asks for the board one request at a time, and
the next poll waits for the one under way.

Only after GitHub failed to answer does the session keep working on the last
confirmation, and only while that failure becomes known less than 5 minutes
after the confirmation: a check started at 4 min 57 s that fails 5 seconds
later answers `503`. A new attempt comes at most every 10 seconds, counted from
the failure. After those 5 minutes the session gets `503 github_unavailable`
until GitHub answers again.

Every request that changes something (`POST`) sends `X-CSRF-Token` with the
value from `GET api/me`. The server also rejects a foreign `Origin`.

### `GET api/me`

```json
{
  "login": "octocat",
  "name": "The Octocat",
  "avatarUrl": "https://avatars.githubusercontent.com/u/583231?v=4",
  "repo": "OWNER/REPO",
  "csrfToken": "opaque"
}
```

## 4. Board

### `GET api/board`

Returns every open issue, plus issues closed in the last `doneWindowDays` days.
Pull requests are not cards.

```json
{
  "repo": "OWNER/REPO",
  "version": "opaque, changes whenever any field below changes",
  "generatedAt": "2026-12-23T22:10:05Z",
  "lastIngestAt": "2026-12-23T22:09:41Z",
  "doneWindowDays": 30,
  "milestones": [
    {
      "number": 3,
      "title": "Phase 1 · Multi-project",
      "description": "Exit criterion ...",
      "state": "open",
      "dueOn": null,
      "openIssues": 4,
      "closedIssues": 9,
      "url": "https://github.com/OWNER/REPO/milestone/3"
    }
  ],
  "issues": [
    {
      "number": 142,
      "title": "Reject a lease that expired before dispatch",
      "url": "https://github.com/OWNER/REPO/issues/142",
      "state": "open",
      "column": "review",
      "anomaly": null,
      "labels": ["state:review", "review:approved", "merge:human", "type:fix"],
      "isEpic": false,
      "milestone": 3,
      "pr": {
        "number": 151,
        "state": "open",
        "ci": "success",
        "url": "https://github.com/OWNER/REPO/pull/151"
      },
      "createdAt": "2026-12-20T14:02:11Z",
      "updatedAt": "2026-12-23T21:58:30Z"
    }
  ]
}
```

Field rules:

- `column` is one of `todo`, `in-progress`, `review`, `blocked`, `done`, `none`.
  A closed issue (`state` is `closed`) is always `done` with `anomaly` `null`,
  whatever its labels say, so an issue closed by hand does not sit in a working
  column for `doneWindowDays` days. For an open issue, exactly one known
  `state:*` label gives that column. Zero or more than one gives `none`, with
  `anomaly` set to `missing-state` or `multiple-states`. A `state:*` value that
  is not a column does not count. Otherwise `anomaly` is `null`.
- `labels` is every label of the issue, unchanged. The browser picks the
  markers it shows (`human:pending`, `human:decided`, `review:approved`,
  `review:changes-requested`, `merge:human`).
- `isEpic` is true when the issue has the `epic` label. Epics are returned and
  the browser hides them from the columns.
- `milestone` is the milestone number, or `null`.
- `pr` is the most recently created pull request linked to the issue, or `null`.
  `pr.state` is `open`, `merged` or `closed`. `pr.ci` is `success`, `failure`,
  `pending` or `unknown`. Known gap of cut 1: the database links a pull request
  to the first issue it references only, so an issue that shares a pull request
  with another one can show `null`.
- `version` also covers `lastIngestAt`, so it changes on every sync, even when
  no card changed.
- `updatedAt` is GitHub's `updatedAt` of the issue, or `null` while the database
  has no time for it (a row written before the first sync that stores the
  times). The web app shows no time for it and puts it last in Done.

`ETag` carries `version` as a quoted string (`ETag: "v123"`). The web app sends
`If-None-Match: "v123"`. The server compares after dropping a leading `W/` and
the quotes, so a proxy that weakens the tag does not break it. With a match the
answer is `304` with no body. `version` only uses letters, digits, `-`, `_`
and `.`.

### `GET api/events` (server-sent events)

`Content-Type: text/event-stream`. The server sends:

```
event: board
data: {"version":"opaque"}

```

- once right after the connection opens, and
- after each ingest run that changed an issue, a pull request or a milestone.
  A sync that changed none of them sends no event, although `version` moved.

A comment line (`: keep-alive`) goes out at least every 25 seconds. On a `board`
event with a new version the browser fetches `GET api/board` again. The browser
also asks for `GET api/board` with `If-None-Match` every 60 seconds while the
stream is open and every 20 seconds while it is down, so a change still reaches
the screen within 60 seconds when the stream is lost. A browser stops retrying
an event stream by itself once the server answers it with an error status, so
the web app opens it again 10 seconds later, until it is back.

Target, measured from the label change on GitHub: card moved within 60 seconds
with the webhook, within 6 minutes without it.

## 5. Issue panel

### `GET api/issues/{number}`

Read live from GitHub on each call. The database keeps only current labels, so
the history and the comments cannot come from it.

```json
{
  "number": 142,
  "title": "Reject a lease that expired before dispatch",
  "url": "https://github.com/OWNER/REPO/issues/142",
  "state": "open",
  "column": "review",
  "anomaly": null,
  "labels": ["state:review", "review:approved", "merge:human", "type:fix"],
  "isEpic": false,
  "milestone": 3,
  "pr": { "number": 151, "state": "open", "ci": "success", "url": "https://github.com/OWNER/REPO/pull/151" },
  "author": { "login": "octocat", "avatarUrl": "https://...", "isBot": false },
  "createdAt": "2026-12-20T14:02:11Z",
  "updatedAt": "2026-12-23T21:58:30Z",
  "body": "Markdown source of the issue body",
  "timeline": [
    {
      "id": "event-9912",
      "kind": "labeled",
      "actor": { "login": "relentless-cloud[bot]", "avatarUrl": "https://...", "isBot": true },
      "createdAt": "2026-12-23T21:40:02Z",
      "label": "state:review"
    },
    {
      "id": "comment-2231",
      "kind": "commented",
      "actor": { "login": "octocat", "avatarUrl": "https://...", "isBot": false },
      "createdAt": "2026-12-23T21:58:30Z",
      "body": "Markdown source of the comment",
      "url": "https://github.com/OWNER/REPO/issues/142#issuecomment-2231"
    }
  ],
  "timelineTruncated": false
}
```

- `timeline` is ascending by `createdAt`, the same order and the same authors
  GitHub shows.
- `kind` is one of `labeled`, `unlabeled`, `commented`, `closed`, `reopened`,
  `milestoned`, `demilestoned`. Other GitHub events are left out.
- `label` is present for `labeled` and `unlabeled`. `body` and `url` are present
  for `commented`. `milestoned` and `demilestoned` carry `milestoneTitle`.
- `timelineTruncated` is true when the server stopped before the end. The
  server reads from the oldest entry, so the newest entries are the ones left
  out. The browser says so below the list and links to the issue on GitHub.
- `body` is source text. Issue descriptions render as Markdown with raw HTML disabled. Comments remain plain text.

### `POST api/issues/{number}/comments`

Request, with `X-CSRF-Token`:

```json
{ "body": "1 to 65536 characters" }
```

Answer `201`:

```json
{ "item": { "id": "comment-2240", "kind": "commented", "actor": { "login": "octocat", "avatarUrl": "https://...", "isBot": false }, "createdAt": "2026-12-23T22:11:40Z", "body": "...", "url": "https://..." } }
```

The comment is created with the token of the signed-in user. It adds no label
and starts no agent run.

### `GET api/dashboard`

Reads the configured repository's aggregate row in `ui_dashboard`. The response
has counts for `runs`, `prs`, `issues`, `scores`, `ciRework`, `toolErrors`, `turns`
and `turnCap`, plus `resolutionRate` in percent and `totalCost` and
`costPerResolution` in USD. Missing rates or costs are null.
After the first collection, `reports` adds the repository's `pullRequests` (newest
number first), `byIssue` run outcomes, top 15 `tools` by calls, `agents` by cost,
and `lastIngest` (batch timestamp and source counts, or null). Batch counts
include the full Langfuse input, while overview scores are repository-specific.
The server reads a projection via `ui_delivery`, without raw trace or score access.

### `POST api/issues/{number}/decide`

Use the same session, Origin and CSRF checks as a comment. No parameters.
The signed-in user adds `human:decided` and removes only `human:pending`.
Success returns 200 with `{"number":142,"decided":true}` for issue 142.
A closed, non-blocked, already decided or non-pending issue returns 409.
On 502 inspect the labels before retrying, as the first write may have succeeded.

## 6. Reserved for later cuts

- `POST api/issues`, `POST api/milestones`.
- Comment and send to the agent (`human:comment`).

## 7. Open points

Choices of the service owner on 2026-12-23. All are proposals until the
independent review and the security review.

| # | Point | Choice | Still open |
|---|---|---|---|
| 1 | Hostname or path prefix for the service behind Caddy | Own hostname, `board.<HOST>`, in a separate site block. The session cookie and the scripts share no origin with Metabase, and `/hooks/github` is untouched | Certificate for the new hostname is not proven |
| 2 | How the built web app reaches the host, given that a release is a git archive of a `main` SHA | CI builds `ui/web` and the release script appends `ui/web/dist` to the archive. The script fails when the build is missing | Needs `ui/web` committed with its lockfile |
| 3 | GitHub OAuth App or user tokens of a GitHub App, and the scopes that follow | A dedicated GitHub App with expiring user tokens: Issues read and write, Metadata read, installed on the target repository only. An OAuth App would need the `repo` scope, which can write to every private repository of the user | The security review of 2026-12-23 approved it with conditions: token expiry is mandatory, the host's read token covers the target repository only, and the allowlist holds account ids. The conditions are in service commit `03d0e96` and wait for a second look. A person with admin rights creates the app |
| 4 | Whether the static shell should also need a session | Served without a session for now. It holds no data and no secret, and `api/*` answers `401` | The security review of 2026-12-23 accepted it for data. The compiled script is public this way, so the licence of the component pack has to allow that before a deploy |
