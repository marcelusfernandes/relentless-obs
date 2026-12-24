# Board UI · web app

The browser side of the board: columns by `state:*` label, an issue panel with one
timeline, and a comment box. It talks to the `ui` service of this repo through
[`docs/board-ui/api-contract.md`](../../docs/board-ui/api-contract.md) and to
nothing else. It holds no secret and no data of its own.

Scope is cut 1 ("see and talk"). Creating issues and milestones (cut 2) and the
dashboard numbers (cut 3) are not here yet; the Dashboard page is a placeholder.

## Run it

Node 22 or newer.

```sh
npm ci
npm run typecheck     # TypeScript, strict, the copied components included
npm test              # unit tests of the pure helpers (node:test)
npm run build         # static files in dist/, with relative URLs
```

Local work, without the real service:

```sh
npm run mock          # the stand-in API on 127.0.0.1:8787, made-up data
npm run dev           # the app on 127.0.0.1:5180, proxies api/ and auth/ to the mock
```

The built app on one port, the way the service will serve it:

```sh
npm run build
node mock/server.mjs --static dist --prefix /board --live
# http://127.0.0.1:8787/board/   (--live: card #142 changes state every 8 seconds)
```

`mock/server.mjs` is for local work only. Its sign-in lets anyone in. It must
never be deployed and is not part of `dist/`.

## How it is built

| Path | What it holds |
|---|---|
| `src/components/ui/` | affectUI components, copied **unchanged** (see below) |
| `src/relentless/types.ts` | The shapes of the contract |
| `src/relentless/api.ts` | The only place that calls the server |
| `src/relentless/use-board.ts` | Loads the board, refetches on a server event, every 60 s (every 20 s while the event stream is down), and when the tab comes back |
| `src/relentless/logic.ts` | Pure helpers: columns, markers, filters, routes, the stale rule, the room left for the sidebar and the panel (`roomAt`). Tested in `logic.test.ts` |
| `src/relentless/comments.ts` | Comments being written and sent, kept by issue: the draft, the send in flight and its answer stay with their issue. No React. Tested in `comments.test.ts` |
| `src/relentless/use-comments.ts` | Gives that store to the screens |
| `src/relentless/strings.ts` | Every sentence the UI shows, in one file |
| `src/relentless/board.tsx` | Board page |
| `src/relentless/issue-panel.tsx` | Issue panel: facts, description, timeline, comment box. It opens over the board from the right (the shell's work area as a drawer, styled in the last block of `styles.ts`); Escape closes it. A comment being written is kept per issue, in memory only, until it is sent or the person signs out or reloads. The panel never covers the sidebar or the last 284 px of the board, and the bar, the filters and the notice step aside by what it covers |
| `src/relentless/pages.tsx` | Milestones, Dashboard placeholder, sign-in page, sign-out page, account menu |
| `src/relentless/styles.ts` | Styles of our own screens, built on the shell's variables |
| `src/relentless/shell-fit.ts` | Fits the shell from outside: switches off its sample menus and search, sets the limits of its two drag handles to the width of the moment, never lets the panel open empty (see Known gaps) |
| `src/relentless/marks.tsx` | State mark, initials avatar, label badges |
| `mock/server.mjs` | Stand-in for the service |

Rules the code keeps:

- **The server decides the column.** The browser never derives it from labels.
- **No state writes.** No drag, no label change. The one write is a comment.
- **GitHub text is text.** Titles, descriptions and comments are rendered as plain
  text, never as HTML. Links leave the app only to `https://github.com/`.
- **No remote images.** Avatars are initials, so the page loads nothing from
  another origin. A strict `Content-Security-Policy` (`default-src 'self'`,
  plus `style-src 'self' 'unsafe-inline'` for the components' own style tags)
  fits the app as it is.
- **Relative URLs only** (`api/...`, `auth/...`, `./assets/...`), so the service can
  sit on its own hostname or under a path prefix that ends in a slash.
- **A card that changes state** shows the new state where it is for 0.9 s, then
  glides to its column. With "reduce motion" on, it just moves.
- **Stale data is said out loud**: a notice appears when the last sync with GitHub
  is older than 12 minutes or a refresh fails.
- **An open issue says when it is stale too**: if its refresh fails, the panel
  keeps what it has, says that it may be out of date and offers another try.
- **A comment belongs to its issue.** Its text, the send in flight and the
  answer ("posted" or the error) stay with the issue they were written on,
  whatever is on screen when the answer comes. One send at a time per issue.
- **Signed out means confirmed.** Signing out takes the data off the screen at
  once and shows the sign-in page only after the service confirmed it (`204`,
  or `401` when the session was already over). Otherwise a page says that the
  browser may still be signed in and offers another try.
- **The board keeps at least one column beside the panel** on wide screens: the
  sidebar and the panel can be dragged only as far as that leaves room
  (`roomAt`). With little room the bar drops the repository name, the sync
  badge and the counters.

Addresses: `#/board`, `#/board?milestone=3`, `#/board?milestone=none`,
`#/issues/142`, `#/milestones`, `#/dashboard`.

## Design system

Everything visible comes from the affectUI pack, "clean" style, inside its App
Shell. The files in `src/components/ui/` are copies of the pack, so an update
of the pack is a file replacement. The free files are byte-for-byte copies. The
three Pro files carry the affectUI Pro notice as line 1 and are byte-for-byte
copies from line 2 on: **put the notice back after every replacement**
(`src/pro-notice.test.ts` fails without it). First 16 hex digits of each
SHA-256, of the file as it is here:

| File | SHA-256 (start) | Licence |
|---|---|---|
| `app-shell.tsx` | `5f51c78a69b1f5ad` | Pro |
| `badge-clean.tsx` | `d5e6309addea4d8a` | Free (MIT) |
| `button-clean.tsx` | `686046d5fbe47b1d` | Free (MIT) |
| `command-menu-clean.tsx` | `03c4b7cf48b8d1a7` | Pro |
| `context-menu-clean.tsx` | `9e266543fd06dfcd` | Free (MIT) |
| `dropdown-menu-clean.tsx` | `275763b7527f9f77` | Free (MIT) |
| `empty-state-clean.tsx` | `495f16a093feb816` | Free (MIT) |
| `filter-menu-clean.tsx` | `4401ddf8546c4067` | Free (MIT) |
| `icon-button-clean.tsx` | `ce35654ae863e861` | Free (MIT) |
| `popover-clean.tsx` | `1115cc51917c9d69` | Free (MIT) |
| `setup-guide-clean.tsx` | `7e999afbaa50fd34` | Pro |
| `skeleton-clean.tsx` | `1664e4f6df2a4965` | Free (MIT) |
| `spinner-clean.tsx` | `e53e0798e1d6ad45` | Free (MIT) |
| `text-field-clean.tsx` | `87a72ec504b23ff0` | Free (MIT) |
| `tooltip-clean.tsx` | `248d67efb0b588fb` | Free (MIT) |

The board, cards and panel follow the pack's `kanban` screen. The "new state in
place, then glide" motion follows its `agent-inbox-board` screen.

### Licence of the affectUI files

Terms read on 2026-12-24: <https://www.affectui.com/license> and section 5 of
<https://www.affectui.com/terms>.

- **Pro files** (`app-shell.tsx`, `command-menu-clean.tsx`,
  `setup-guide-clean.tsx`) stay under the affectUI Pro licence, not under any
  licence of this repository. The terms allow Pro files in a public repository
  as part of a product, with this notice at the top of each Pro file:
  "affectUI Pro – licensed under https://www.affectui.com/license, not under
  this project's open-source license. Don't copy it out of this project."
  Whoever forks this repository may run it, but needs a licence of their own
  to use these files anywhere else.
- `src/relentless/board.tsx` is our own file, but it takes about 30 lines from
  the Pro screens `kanban` and `agent-inbox-board` (the card motion, the
  loading cards), so it carries the same notice. `issue-panel.tsx`,
  `marks.tsx` and `styles.ts` follow the look of `kanban` and share no code
  with it beyond a few one-line idioms: no notice.
- **Free files** (the other twelve) are MIT. Their licence text is in
  `THIRD-PARTY-NOTICES.md` and has to stay with the code.
- Not allowed with Pro files: publishing them on their own (files, package,
  registry, download), or as part of a UI kit, template or component library.
  Do not copy them out of this project.

Open points, for a human:

1. Commits `8605e05` and `180b2b9` of this branch hold the Pro files without
   the notice, and the repository is public. The notice is there from the next
   commit on. Whether the older commits have to be removed is not decided.
2. The licence is per seat (one person who works with the Pro source, or a
   team plan). Which plan covers this project is the licence holder's to
   confirm.

## Known gaps

1. **The shell's sample content.** `app-shell.tsx` ships a workspace menu, an
   account menu and a search box whose command menu (⌘K) lists sample entries
   ("Write an email", "Add contact to CRM"). Props cannot replace them, and the
   file stays an unchanged copy, so all three are switched off from outside:
   `src/relentless/shell-fit.ts` and the last block of `styles.ts`. The account
   menu with "Sign out" sits in the page bar. A reviewer may prefer a small
   patch of the copied file instead; that trades easy pack updates for less
   workaround code.
2. **One JavaScript file of about 705 kB (193 kB gzipped).** Most of it is the
   App Shell. Fine for an internal tool; splitting it is possible later.
3. **Description and comments are plain text.** Markdown is not rendered in cut 1.
4. **Not proven against GitHub or the host yet.** The app has run against the
   mock and, on 2026-12-23, against the `ui` service of this repo with GitHub
   and Postgres simulated by the fakes in `tests/ui_fakes.py`. Real sign-in,
   real webhook timing and the deployed host are still to be tested.
5. **UI text is English**, all of it in `strings.ts`. Another language is a
   change to that one file.
6. **Epics are only hidden.** The cut asks for epics as a filter or grouper. The
   contract has `isEpic` and no link from an issue to its epic, so the app
   cannot group by epic yet. That needs the service first.
7. **The sidebar handle can announce a stale width.** After the sidebar was
   dragged wide and the window then shrinks, the sidebar is drawn narrower (it
   has to leave room for a column), while the shell's handle still announces
   the dragged value until it is moved again. The shell keeps that number to
   itself, and its file stays an unchanged copy.
