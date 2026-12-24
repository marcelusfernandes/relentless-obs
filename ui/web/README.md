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
| `src/relentless/logic.ts` | Pure helpers: columns, markers, filters, routes, the stale rule. Tested in `logic.test.ts` |
| `src/relentless/strings.ts` | Every sentence the UI shows, in one file |
| `src/relentless/board.tsx` | Board page |
| `src/relentless/issue-panel.tsx` | Issue panel: facts, description, timeline, comment box. It opens over the board from the right (the shell's work area as a drawer, styled in the last block of `styles.ts`); Escape closes it. A comment being written is kept per issue, in memory only, until it is sent or the person signs out or reloads. The panel never covers the sidebar or the last 284 px of the board, and the bar, the filters and the notice step aside by what it covers |
| `src/relentless/pages.tsx` | Milestones, Dashboard placeholder, sign-in page, account menu |
| `src/relentless/styles.ts` | Styles of our own screens, built on the shell's variables |
| `src/relentless/shell-fit.ts` | Switches off the shell's sample menus and search (see Known gaps) |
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

Addresses: `#/board`, `#/board?milestone=3`, `#/board?milestone=none`,
`#/issues/142`, `#/milestones`, `#/dashboard`.

## Design system

Everything visible comes from the affectUI pack, "clean" style, inside its App
Shell. The files in `src/components/ui/` are byte-for-byte copies, so an update
of the pack is a file replacement. First 16 hex digits of each SHA-256:

| File | SHA-256 (start) |
|---|---|
| `app-shell.tsx` | `94d078a5c4131c89` |
| `badge-clean.tsx` | `d5e6309addea4d8a` |
| `button-clean.tsx` | `686046d5fbe47b1d` |
| `command-menu-clean.tsx` | `1c8802c7c771d4d5` |
| `context-menu-clean.tsx` | `9e266543fd06dfcd` |
| `dropdown-menu-clean.tsx` | `275763b7527f9f77` |
| `empty-state-clean.tsx` | `495f16a093feb816` |
| `filter-menu-clean.tsx` | `4401ddf8546c4067` |
| `icon-button-clean.tsx` | `ce35654ae863e861` |
| `popover-clean.tsx` | `1115cc51917c9d69` |
| `setup-guide-clean.tsx` | `4fbb24b69b082ecb` |
| `skeleton-clean.tsx` | `1664e4f6df2a4965` |
| `spinner-clean.tsx` | `e53e0798e1d6ad45` |
| `text-field-clean.tsx` | `87a72ec504b23ff0` |
| `tooltip-clean.tsx` | `248d67efb0b588fb` |

The board, cards and panel follow the pack's `kanban` screen. The "new state in
place, then glide" motion follows its `agent-inbox-board` screen.

The pack includes paid (Pro) items. **Keep these files in a private repository**
until the licence terms are checked by a human.

## Known gaps

1. **The shell's sample content.** `app-shell.tsx` ships a workspace menu, an
   account menu and a search box whose command menu (⌘K) lists sample entries
   ("Write an email", "Add contact to CRM"). Props cannot replace them, and the
   file stays an unchanged copy, so all three are switched off from outside:
   `src/relentless/shell-fit.ts` and the last block of `styles.ts`. The account
   menu with "Sign out" sits in the page bar. A reviewer may prefer a small
   patch of the copied file instead; that trades easy pack updates for less
   workaround code.
2. **One JavaScript file of about 690 kB (190 kB gzipped).** Most of it is the
   App Shell. Fine for an internal tool; splitting it is possible later.
3. **Description and comments are plain text.** Markdown is not rendered in cut 1.
4. **Not proven against GitHub or the host yet.** The app has run against the
   mock and, on 2026-12-23, against the `ui` service of this repo with GitHub
   and Postgres simulated by the fakes in `tests/ui_fakes.py`. Real sign-in,
   real webhook timing and the deployed host are still to be tested.
5. **UI text is English**, all of it in `strings.ts`. Another language is a
   change to that one file.
