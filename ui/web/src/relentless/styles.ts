// Styles of the board's own screens. Colours, radii and shadows come from the affectUI App Shell's variables
// (--ink, --muted, --card …) and its --aui-* tokens, so a theme set on the shell reaches these screens too.
// Bar, columns, cards, activity list and reply box follow the affectUI `kanban` screen.
export const css = /* css */ `
.rl-board, .rl-page { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.rl-board, .rl-page, .rl-panel { --rl-focus: var(--aui-focus, rgba(0, 96, 226, 0.7)); }
:where(.dark, [data-theme="dark"]) :is(.rl-board, .rl-page, .rl-panel) { --rl-focus: var(--aui-focus, rgba(77, 141, 255, 0.8)); }

/* ---------- Bar: where you are on the left, tools and the account on the right ---------- */
.rl-bar { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 12px; height: var(--as-head-h, 48px); padding: 0 12px 0 20px; }
.ui-as-app[data-panel="closed"] .rl-bar { padding-right: 52px; }
.rl-bar__path { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 13px; color: var(--muted); white-space: nowrap; }
.rl-bar__path > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.rl-bar__path i { font-style: normal; color: var(--faint); }
.rl-bar__path b { flex: none; font-weight: 500; color: var(--ink); }
.rl-bar__tools { display: flex; flex: none; align-items: center; gap: 6px; }
.rl-bar__sync { display: inline-flex; margin-right: 4px; }
.rl-bar__menu .ui-as-menu { min-width: 220px; }
.rl-tool { display: inline-flex; align-items: center; gap: 6px; max-width: 260px; height: 30px; padding: 0 10px; border-radius: calc(var(--aui-radius-sm, 5px) + 3px); font-size: 13px; color: var(--muted); transition: background-color 140ms ease, color 140ms ease; }
.rl-tool:hover, .rl-tool[aria-expanded="true"] { background: var(--hover); color: var(--ink); }
.rl-tool[data-active] { background: var(--chip); color: var(--ink); }
.rl-tool__clip { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.rl-tool > svg { flex: none; }
.rl-account { display: grid; flex: none; place-items: center; width: 28px; height: 28px; border-radius: 50%; background: var(--accent-soft); font-size: 10.5px; font-weight: 600; color: var(--accent); }
.rl-account:hover, .rl-account[aria-expanded="true"] { box-shadow: 0 0 0 2px var(--chip); }
.rl-account__who { display: grid; gap: 1px; padding: 8px 10px 6px; font-size: 13px; }
.rl-account__who small { font-size: 11.5px; color: var(--faint); }
.rl-account__who b { font-weight: 500; color: var(--ink); }
.rl-account__who span { font-size: 12px; color: var(--muted); }

/* ---------- Toolbar: which issues ---------- */
.rl-toolbar { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 12px; padding: 0 12px 10px 14px; }
.rl-scopes { display: flex; gap: 4px; }
.rl-scopes button { display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 10px; border-radius: calc(var(--aui-radius-sm, 5px) + 3px); box-shadow: inset 0 0 0 0.5px var(--line-strong); font-size: 13px; color: var(--muted); transition: background-color 140ms ease, color 140ms ease; }
.rl-scopes button:hover { color: var(--ink); }
.rl-scopes button[aria-selected="true"] { background: var(--chip); box-shadow: none; font-weight: 500; color: var(--ink); }
.rl-scopes button span { font-size: 12px; font-weight: 400; color: var(--faint); font-variant-numeric: tabular-nums; }

/* A quiet line when the board could not refresh or the sync is late */
.rl-notice { display: flex; flex: none; flex-wrap: wrap; gap: 4px 8px; margin: 0 12px 10px 14px; padding: 8px 12px; border-radius: calc(var(--aui-radius, 7px) + 1px); background: color-mix(in srgb, var(--aui-amber, #e8b000) 12%, transparent); font-size: 12.5px; line-height: 18px; color: var(--text); }
.rl-notice b { font-weight: 500; color: var(--ink); }

/* ---------- Columns ---------- */
.rl-columns { display: flex; flex: 1; gap: 10px; min-height: 0; padding: 0 12px 12px; overflow-x: auto; overscroll-behavior-x: contain; }
.rl-col { display: flex; flex: 1 0 248px; flex-direction: column; max-width: 340px; min-width: 0; min-height: 0; padding: 4px; border-radius: calc(var(--aui-radius-lg, 10px) + 4px); background: var(--frame); }
.rl-col__head { display: grid; grid-template-columns: minmax(24px, auto) minmax(0, 1fr) minmax(24px, auto); align-items: center; height: 36px; padding: 0 6px; }
.rl-col__label { overflow: hidden; font-size: 11px; font-weight: 500; letter-spacing: 0.08em; text-align: center; text-transform: uppercase; white-space: nowrap; text-overflow: ellipsis; color: var(--muted); }
.rl-count { justify-self: end; min-width: 20px; padding: 0 5px; border-radius: calc(var(--aui-radius-sm, 5px) + 1px); background: var(--chip); font-size: 11.5px; line-height: 18px; text-align: center; color: var(--muted); font-variant-numeric: tabular-nums; }
.rl-col__cards { display: flex; flex: 1; flex-direction: column; gap: 6px; min-height: 0; margin: 0 -4px -4px; padding: 2px 4px 8px; overflow-y: auto; scrollbar-width: none; }
.rl-col__cards::-webkit-scrollbar { display: none; }
.rl-col__empty { margin: 6px 8px; font-size: 12.5px; color: var(--faint); }

/* Card: state mark and title, the markers that need a human eye, then number, milestone and pull request */
.rl-card { display: flex; flex: none; flex-direction: column; gap: 8px; padding: 12px 14px 10px; border-radius: var(--aui-radius-lg, 10px); background: var(--card); box-shadow: var(--card-shadow); cursor: pointer; transition: box-shadow 160ms ease; }
.rl-card:hover { box-shadow: var(--card-shadow-hover); }
.rl-card:focus-visible { outline: 2px solid var(--rl-focus); outline-offset: -2px; }
.rl-card[data-open] { box-shadow: var(--card-shadow-hover), inset 0 0 0 1.5px var(--accent); }
.rl-card[data-skel] { pointer-events: none; }
.rl-card__title { display: flex; align-items: flex-start; gap: 8px; min-width: 0; font-size: 13px; font-weight: 500; line-height: 20px; color: var(--ink); }
.rl-card__title > svg { flex: none; margin-top: 3px; }
.rl-card__title > span { display: -webkit-box; min-width: 0; overflow: hidden; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow-wrap: anywhere; }
.rl-card__marks { display: flex; flex-wrap: wrap; gap: 4px; margin-left: 22px; }
.rl-card__foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; min-height: 20px; margin-left: 22px; font-size: 12px; color: var(--faint); font-variant-numeric: tabular-nums; }
.rl-card__id { display: inline-flex; gap: 8px; min-width: 0; white-space: nowrap; }
.rl-card__ms { min-width: 0; overflow: hidden; text-overflow: ellipsis; color: var(--muted); }
.rl-card__pr { display: inline-flex; flex: none; align-items: center; gap: 4px; color: var(--muted); }
.rl-card__pr i { width: 6px; height: 6px; border-radius: 50%; background: var(--line-strong); }
.rl-card__pr[data-ci="success"] i { background: var(--aui-success, #1e8a4f); }
.rl-card__pr[data-ci="failure"] i { background: var(--aui-red, #f04438); }
.rl-card__pr[data-ci="pending"] i { background: var(--aui-amber, #e8b000); }
.rl-card__pr[data-state="merged"] { color: var(--aui-purple, #a651f0); }

/* State marks */
.rl-state { flex: none; width: 14px; height: 14px; color: var(--muted); }
.rl-state[data-column="in-progress"] { color: var(--aui-purple, #a651f0); }
.rl-state[data-column="review"] { color: var(--aui-blue, #4fb0fe); }
.rl-state[data-column="blocked"] { color: var(--aui-red, #f04438); }
.rl-state[data-column="done"] { color: var(--aui-success, #1e8a4f); }
.rl-state[data-column="none"] { color: var(--aui-amber, #e8b000); }

.rl-fill { display: flex; flex: 1; flex-direction: column; min-height: 0; padding: 0 12px 12px; }
.rl-fill > .ui-as-empty { flex: 1; justify-content: center; margin-top: 0; }

/* ---------- The issue, in the panel that opens over the board ---------- */
.rl-panel { display: flex; flex-direction: column; gap: 10px; min-height: 100%; padding: 16px 18px 20px; font-size: 13px; color: var(--text); }
.rl-panel--empty { justify-content: center; }
.rl-panel__head { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 12.5px; color: var(--muted); }
.rl-panel__id { display: inline-flex; align-items: center; gap: 7px; font-variant-numeric: tabular-nums; }
.rl-panel__link { display: inline-flex; align-items: center; gap: 5px; color: var(--muted); text-decoration: none; }
a.rl-panel__link:hover, a.rl-panel__pr:hover { color: var(--ink); text-decoration: underline; }
.rl-panel__title { margin: 0; overflow-wrap: anywhere; font-size: 17px; font-weight: 500; line-height: 24px; letter-spacing: -0.1px; color: var(--strong); }
.rl-panel__marks { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.rl-panel__facts { display: grid; gap: 2px; margin: 4px 0 0; padding: 8px 12px; border-radius: calc(var(--aui-radius-lg, 10px) + 2px); background: var(--card); box-shadow: var(--card-shadow); }
.rl-panel__facts > div { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; min-height: 28px; }
.rl-panel__facts dt { flex: none; color: var(--muted); }
.rl-panel__facts dd { min-width: 0; margin: 0; overflow-wrap: anywhere; text-align: right; color: var(--ink); }
.rl-panel__pr { display: inline-flex; align-items: center; gap: 5px; color: var(--ink); text-decoration: none; }
.rl-panel__labels { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 4px; padding: 4px 0; }
.rl-label { max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; padding: 1px 8px; border-radius: calc(var(--aui-radius-sm, 5px) + 1px); background: var(--chip); font-size: 12px; line-height: 18px; color: var(--text); }
.rl-panel__section { display: flex; flex-direction: column; margin-top: 8px; padding-top: 14px; border-top: 1px solid var(--line-soft, var(--line)); }
.rl-panel__section h3 { margin: 0 0 8px; font-size: 13px; font-weight: 500; color: var(--ink); }
.rl-panel__body[data-empty] { margin: 0; color: var(--faint); }
.rl-description { min-width: 0; }
.rl-description[data-folded] { max-height: 210px; overflow-y: auto; }
.rl-md { font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
.rl-md :is(h1,h2,h3,h4,h5,h6) { font-size: 14px; font-weight: 600; margin: 14px 0 6px; line-height: 1.35; color: var(--strong); }
.rl-md h1 { font-size: 17px; }
.rl-md h2 { font-size: 15px; }
.rl-md :is(p,ol,ul,pre,blockquote,.rl-md__table) { margin: 8px 0; }
.rl-md > :first-child { margin-top: 0; }
.rl-md > :last-child { margin-bottom: 0; }
.rl-md :is(ol,ul) { padding-left: 22px; }
.rl-md ul { list-style: disc; }
.rl-md ol { list-style: decimal; }
.rl-md li.task-list-item { list-style: none; }
.rl-md input[type=checkbox] { margin: 0 5px 0 -20px; vertical-align: middle; }
.rl-md a { color: var(--accent); text-decoration: underline; text-underline-offset: 2px; }
.rl-md blockquote { padding-left: 12px; border-left: 3px solid var(--line-strong); color: var(--muted); }
.rl-md :is(code,pre) { font: 12px/1.55 ui-monospace,monospace; background: var(--chip); border-radius: 4px; padding: 2px 4px; }
.rl-md pre { padding: 10px; overflow-x: auto; white-space: pre; }
.rl-md pre code { padding: 0; }
.rl-md__table { overflow-x: auto; }
.rl-md table { border-collapse: collapse; }
.rl-md :is(th,td) { padding: 4px 9px; border: 1px solid var(--line); }
.rl-md th { background: var(--chip); }
.rl-decision { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-left: auto; }
.rl-decision > span { flex: 1 1 190px; }
.rl-decision [role=alert] { color: var(--aui-red, #be3535); }

.rl-dash { flex: 1; min-height: 0; overflow-y: auto; padding: 18px clamp(14px, 4%, 60px) 40px; color: var(--text); font-size: 13px; font-variant-numeric: tabular-nums; }
.rl-dash > header, .rl-overview { max-width: 1000px; margin-inline: auto; }
.rl-dash > header { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; margin-bottom: 24px; color: var(--muted); }
.rl-dash h1 { margin: 0 0 5px; color: var(--strong); font-size: 23px; font-weight: 550; letter-spacing: -.6px; }
.rl-dash h2 { margin: 0; color: var(--ink); font-weight: 500; font-size: 14px; }
.rl-dash { container-type:inline-size; }
.rl-dash > header, .rl-overview { max-width:1180px; }
.rl-overview { display:grid; grid-template-columns:minmax(0,1fr); gap:20px; --dr-teal:#23998f; --dr-amber:#eead34; }
.dr-box, .dr-metrics { background:var(--card); border:1px solid var(--line); border-radius:12px; min-width:0; overflow:hidden; }
.dr-metrics { display:grid; margin:0; grid-template-columns:repeat(4,1fr); gap:1px; background:var(--line); }
.dr-metrics div { background:var(--card); display:flex; flex-direction:column; justify-content:space-between; padding:14px 18px; gap:6px; }
.dr-metrics dt, .dr-counts, .dr-box header span, .dr-box p, .rl-overview footer { font-size:12px; color:var(--muted); }
.dr-metrics dd { font-size:clamp(18px,2.6cqw,26px); letter-spacing:-.6px; margin:0; color:var(--strong); font-weight:550; }
.dr-counts { margin:-8px 2px 2px; word-spacing:2px; }
.rl-overview b { color:var(--ink); font-weight:550; }
.rl-overview footer { line-height:1.9; }
.dr-box header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; padding:16px; }
.dr-box h2 { font-weight:600; }
.dr-box p { margin:12px 16px 24px; }
.dr-filters { display:flex; gap:3px; flex-wrap:wrap; }
.dr-filters button { padding:6px 9px; border-radius:7px; color:var(--muted); font-size:12px; }
.dr-filters button:hover { background:var(--hover); }
.dr-filters button[aria-pressed=true] { background:var(--chip); color:var(--ink); }
.dr-filters b { padding-left:3px; }
.dr-strip { display:flex; gap:2px; margin:0 16px 15px; border-radius:5px; overflow:hidden; height:6px; }
.dr-box [data-kind] { --tone:var(--muted); }
.dr-box :is([data-kind=open],[data-kind=passing],[data-kind=success]) { --tone:#249469; }
.dr-box [data-kind=merged] { --tone:#9464d8; }
.dr-box :is([data-kind=closed],[data-kind=failure],[data-kind=failing]) { --tone:#d65b54; }
.dr-box [data-kind=pending] { --tone:#bc851f; }
.dr-state { white-space:nowrap; }
.dr-strip i, .dr-state::before { background:var(--tone); }
.dr-state::before { content:""; display:inline-block; width:7px; height:7px; border-radius:50%; margin-right:6px; vertical-align:1px; }
.dr-plus { color:#229563; }
.dr-minus { color:#dc554e; }
.dr-scroll { overflow:auto; max-height:370px; }
.rl-overview table { width:100%; text-align:left; white-space:nowrap; font-size:12px; border-spacing:0; }
.rl-overview :is(td,th) { padding:11px 13px; border-top:1px solid var(--line); }
.rl-overview th { font-weight:500; color:var(--muted); position:sticky; top:0; z-index:1; background:var(--card); }
.rl-overview td { color:var(--text); }
.rl-overview tr:hover td { background:var(--hover); }
.rl-overview a { color:var(--accent); }
.rl-overview a:hover { text-decoration:underline; }
.dr-title { display:inline-block; vertical-align:bottom; max-width:clamp(170px,27cqw,390px); margin-left:9px; overflow:hidden; text-overflow:ellipsis; color:var(--ink); }
.dr-pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; }
.dr-list { padding-bottom:12px; }
.dr-list > div { display:flex; justify-content:space-between; align-items:center; gap:6px; padding:8px 16px; font-size:12px; overflow-wrap:anywhere; }
.dr-reading { display:flex; width:61%; justify-content:space-between; align-items:center; gap:8px; font-size:12px; }
.dr-rail { width:63%; display:block; border-radius:4px; overflow:hidden; height:7px; background:var(--chip); }
.dr-rail i { display:block; height:100%; background:var(--dr-teal); }
.dr-plot { display:flex; margin:0 15px 14px; overflow-x:auto; }
.dr-plot a { display:flex; position:relative; align-items:center; justify-content:flex-end; flex:1 0 14px; flex-direction:column; height:135px; margin:25px 0 40px; background:linear-gradient(to top,var(--line) 1px,transparent 1px) 0 0 / 100% 25%; }
.dr-plot i { width:69%; max-width:30px; background:var(--dr-teal); border-radius:3px 3px 0 0; }
.dr-plot[data-field=cost] i, .dr-usage .dr-list i { background:var(--dr-amber); }
.dr-plot small { position:absolute; top:105%; writing-mode:vertical-rl; transform:rotate(180deg); font-size:10px; color:var(--muted); }
.dr-plot strong { display:none; position:absolute; top:-23px; border-radius:4px; padding:2px 4px; background:var(--ink); color:var(--card); font-size:11px; }
.dr-plot a:is(:hover,:focus) strong { display:block; z-index:2; }
.dr-plot a:nth-child(-n+3) strong { left:0; }
.dr-plot a:nth-last-child(-n+3) strong { right:0; }
.dr-plot a:is(:hover,:focus) i { background:var(--accent); }
.dr-usage { grid-template-columns:1.5fr 1fr; }
.dr-usage .dr-scroll { max-height:none; }
.dr-usage .dr-reading { width:100%; min-width:80px; }
.dr-usage td:last-child i { background:#dc745e; }
.dr-usage td { padding-block:6px; }
@container (max-width:800px) {
  .dr-pair { grid-template-columns:minmax(0,1fr); }
  .dr-metrics div { padding:11px; }
}
@container (max-width:540px) {
  .dr-metrics { grid-template-columns:repeat(2,1fr); }
  .dr-filters button { padding:5px; }
  .dr-box header { padding:12px; }
}
.rl-panel__more { align-self: flex-start; margin: 6px 0 0 -8px; padding: 4px 8px; border-radius: calc(var(--aui-radius-sm, 5px) + 2px); font-size: 12.5px; color: var(--muted); }
.rl-panel__more:hover { background: var(--hover); color: var(--ink); }
.rl-panel__hint { margin: 0 0 8px; font-size: 12px; color: var(--faint); }
.rl-panel__hint[data-after-log] { margin: 8px 0 0; }
.rl-panel__hint a { color: inherit; text-decoration: underline; }
/* The last read of the issue failed: what is on screen is the read before it */
.rl-panel__stale { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 10px; margin: 0; padding: 7px 8px 7px 12px; border-radius: calc(var(--aui-radius, 7px) + 2px); background: color-mix(in srgb, var(--aui-amber, #e8b000) 12%, transparent); font-size: 12.5px; line-height: 18px; color: var(--ink); }
.rl-panel__stale button { flex: none; padding: 3px 8px; border-radius: calc(var(--aui-radius-sm, 5px) + 2px); font-size: 12.5px; font-weight: 500; color: var(--ink); }
.rl-panel__stale button:hover { background: var(--hover); }

/* Activity: changes as quiet lines, comments as cards */
.rl-log { display: flex; flex-direction: column; gap: 10px; margin: 2px 0 14px; padding: 0; list-style: none; }
.rl-log__event { display: flex; align-items: flex-start; gap: 9px; font-size: 12.5px; line-height: 20px; color: var(--muted); }
.rl-log__event > span { min-width: 0; overflow-wrap: anywhere; }
.rl-log__event b, .rl-log__who b { font-weight: 500; color: var(--ink); }
.rl-log__event code { display: inline-block; max-width: 100%; margin-left: 4px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; vertical-align: bottom; padding: 1px 6px; border-radius: var(--aui-radius-sm, 5px); background: var(--chip); font: inherit; font-size: 12px; color: var(--text); }
.rl-log__event em { font-style: normal; color: var(--ink); }
.rl-log__bot { margin-left: 5px; padding: 0 5px; border-radius: var(--aui-radius-sm, 5px); box-shadow: inset 0 0 0 0.5px var(--line-strong); font-size: 10.5px; line-height: 15px; color: var(--muted); }
.rl-log time { color: var(--faint); white-space: nowrap; }
.rl-log__comment { padding: 10px 12px; border-radius: calc(var(--aui-radius-lg, 10px) + 2px); background: var(--card); box-shadow: var(--card-shadow); }
.rl-log__who { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 7px; font-size: 12.5px; }
.rl-log__who time { margin-left: auto; font-size: 12px; }
.rl-log__comment p { margin: 6px 0 0; overflow-wrap: anywhere; white-space: pre-wrap; font-size: 13px; line-height: 20px; color: var(--text); }
.rl-avatar { display: grid; flex: none; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--accent-soft); font-size: 8.5px; font-weight: 600; color: var(--accent); }

/* The fixed note on an issue that waits for a decision */
.rl-warning { display: flex; align-items: flex-start; gap: 8px; margin: 0 0 10px; padding: 9px 12px; border-radius: calc(var(--aui-radius, 7px) + 2px); background: color-mix(in srgb, var(--aui-amber, #e8b000) 14%, transparent); font-size: 12.5px; line-height: 18px; color: var(--ink); }
.rl-warning > svg { flex: none; margin-top: 1px; color: var(--aui-amber, #b98900); }

.rl-reply { padding: 10px 10px 8px 12px; border-radius: calc(var(--aui-radius-lg, 10px) + 2px); background: var(--card); box-shadow: var(--card-shadow); }
.rl-reply:focus-within { box-shadow: var(--card-shadow-hover); }
.rl-reply textarea { display: block; width: 100%; min-height: 60px; padding: 0; border: 0; outline: 0; resize: vertical; background: none; font: inherit; font-size: 13px; line-height: 20px; color: var(--ink); }
.rl-reply textarea::placeholder { color: var(--placeholder, var(--faint)); }
.rl-reply__bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; }
.rl-reply__bar small { min-width: 0; font-size: 11.5px; color: var(--faint); }
.rl-reply__bar > :is(button, .ui-buttonc) { flex: none; }
.rl-reply__error { margin: 8px 2px 0; font-size: 12.5px; color: var(--aui-red, #d92d20); }
.rl-reply__ok { display: flex; align-items: center; gap: 6px; margin: 8px 2px 0; font-size: 12.5px; color: var(--muted); }
.rl-reply__ok > svg { flex: none; color: var(--aui-green, #17b26a); }
.rl-reply__ok:empty { display: none; }

/* ---------- Milestones ---------- */
.rl-ms-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); align-content: start; gap: 10px; flex: 1; min-height: 0; margin: 0; padding: 4px 12px 16px 14px; overflow-y: auto; list-style: none; }
.rl-ms { display: flex; flex-direction: column; gap: 8px; padding: 14px 16px 12px; border-radius: calc(var(--aui-radius-lg, 10px) + 2px); background: var(--card); box-shadow: var(--card-shadow); font-size: 13px; color: var(--text); }
.rl-ms[data-state="closed"] { opacity: 0.7; }
.rl-ms__head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.rl-ms__head b { min-width: 0; overflow-wrap: anywhere; font-size: 14px; font-weight: 500; color: var(--strong); }
.rl-ms__head span { flex: none; font-size: 12px; color: var(--faint); font-variant-numeric: tabular-nums; }
.rl-ms p { display: -webkit-box; margin: 0; overflow: hidden; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow-wrap: anywhere; white-space: pre-wrap; line-height: 19px; color: var(--muted); }
.rl-ms__bar { display: block; height: 6px; margin-top: auto; overflow: hidden; border-radius: 3px; background: var(--chip); }
.rl-ms__bar i { display: block; height: 100%; border-radius: 3px; background: var(--aui-success, #1e8a4f); transition: width 400ms var(--ease, ease); }
.rl-ms__foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 12px; font-size: 12.5px; color: var(--muted); font-variant-numeric: tabular-nums; }
.rl-ms__links { display: inline-flex; gap: 4px; margin-right: -8px; }
.rl-ms__links :is(a, button) { padding: 4px 8px; border-radius: calc(var(--aui-radius-sm, 5px) + 2px); font-size: 12.5px; color: var(--muted); text-decoration: none; }
.rl-ms__links :is(a, button):hover { background: var(--hover); color: var(--ink); }

/* ---------- The shell's sample content is not ours (see shell-fit.ts): the workspace name is a plain label,
   the account sits in the bar, the search box with its sample command menu is gone ---------- */
.rl-app .ui-as-side__search { display: none; }
/* The closed work area sits past the right edge: the shell expects its frame to clip it. */
.rl-app { overflow: hidden; }
.rl-app .ui-as-user-menu { display: none; }
.rl-app .ui-as-side__workspace { pointer-events: none; }
.rl-app .ui-as-side__workspace > svg:last-child { display: none; }

/* ---------- The issue opens over the board. The shell docks its work area beside the page on wide screens and
   shows it as a drawer on narrow ones; here it is that drawer at every width: it slides in from the right, over the
   board, which keeps its width. Wide, there is no scrim: the board stays in reach, another card swaps the issue. ---------- */
.rl-app.ui-as-app[data-panel] { --panel-col: 0px; }
/* However wide it is dragged, the panel leaves the sidebar and one column of the board (284 px) in sight. Set here,
   outside the query: the app is the query's container, and a container's own rules cannot sit inside its query. */
.rl-app.ui-as-app { --rl-panel: min(var(--panel-w, 480px), max(320px, 100% - var(--side-col) - 284px)); }
/* The sidebar gives way first: however wide it was dragged, it leaves room for the panel at its narrowest (320 px)
   and that one column. logic.ts (roomAt) gives the drag handles the same limits. */
.rl-app.ui-as-app:not([data-collapsed]) { --side-col: min(var(--side-w, 272px), max(220px, 100% - 604px)); }
@container ui-as (width > 900px) {
  .rl-app.ui-as-app:not([data-collapsed]) > .ui-as-side { width: 100%; }
  .rl-app.ui-as-app:not([data-collapsed]) > .ui-as-resizer[data-edge="left"] { left: calc(var(--side-col) - 6px); }
  .rl-app.ui-as-app[data-panel] > .ui-as-main { margin-right: var(--frame-gap); }
  .rl-app.ui-as-app > .ui-as-panel { grid-area: auto; position: absolute; z-index: 50; top: 0; right: 0; bottom: 0; width: var(--rl-panel); max-width: calc(100% - 56px); margin: 0; padding: 10px 12px; border: 0; border-radius: calc(var(--aui-radius-lg, 10px) + 8px) 0 0 calc(var(--aui-radius-lg, 10px) + 8px); background: var(--panel); box-shadow: 0 0 0 0.5px var(--line-strong), 0 24px 48px -12px rgba(0, 0, 0, 0.28); }
  .rl-app.ui-as-app[data-panel="closed"] > .ui-as-panel { opacity: 1; translate: calc(100% + 24px) 0; transition: translate 380ms var(--ease), visibility 0s 380ms; }
  .rl-app.ui-as-app[data-panel="open"] > .ui-as-panel { translate: 0 0; transition: translate 420ms var(--ease), visibility 0s; }
  /* The handle to drag it wider sits on its left edge, over it */
  .rl-app.ui-as-app > .ui-as-resizer[data-edge="right"] { z-index: 51; top: 0; bottom: 0; right: calc(var(--rl-panel) - 6px); }
  /* What the panel covers of the board is measured by board.tsx (--rl-cover). Everything with a control or words in
     it steps aside by that much, so nothing waits (or takes the focus) under the panel. */
  .rl-app .rl-bar, .rl-app .rl-toolbar { transition: padding-right 380ms var(--ease); }
  .rl-app .rl-notice { transition: margin-right 380ms var(--ease); }
  .rl-app.ui-as-app[data-panel="open"] .rl-bar { padding-right: calc(12px + var(--rl-cover, 0px)); }
  .rl-app.ui-as-app[data-panel="open"] .rl-toolbar { padding-right: calc(12px + var(--rl-cover, 0px)); }
  .rl-app.ui-as-app[data-panel="open"] .rl-notice { margin-right: calc(12px + var(--rl-cover, 0px)); }
  .rl-app.ui-as-app[data-panel="open"] .rl-fill { padding-right: calc(12px + var(--rl-cover, 0px)); }
  /* Little of the board left beside the panel (board.tsx marks it): the bar keeps where you are, the milestone and
     the account, and drops the rest, so nothing in it runs into its neighbour */
  .rl-board[data-tight] .rl-bar__sync, .rl-board[data-tight] .rl-bar__path > :is(span, i), .rl-board[data-tight] .rl-scopes button span { display: none; }
  .rl-board[data-tight] .rl-tool { max-width: 150px; }
  /* The columns run on under the panel, with room to scroll them out from under it. That room adds no width to the
     row (the margins take it back), so the columns keep their size; it only lengthens what can be scrolled. Closing
     gives it back in step. */
  .rl-app .rl-columns::after { content: ""; flex: none; width: 0; height: 1px; margin: 0 0 0 -10px; transition: width 380ms var(--ease), margin-right 380ms var(--ease); }
  .rl-app.ui-as-app[data-panel="open"] .rl-columns::after { width: var(--rl-cover, 0px); margin-right: calc(0px - var(--rl-cover, 0px)); transition: none; }
}

@container ui-as (max-width: 900px) {
  .rl-bar { padding-left: 52px; }
  .rl-col { flex: 0 0 256px; }
}
@container ui-as (max-width: 600px) {
  .rl-bar__sync { display: none; }
  .rl-columns { padding: 0 8px 8px; }
  .rl-toolbar { padding: 0 8px 8px; }
  .rl-scopes button span { display: none; }
  .rl-ms-list { grid-template-columns: minmax(0, 1fr); padding: 4px 8px 12px; }
}
@media (pointer: coarse) {
  .rl-tool, .rl-scopes button { height: 32px; }
  .rl-account { width: 32px; height: 32px; }
}
@media (prefers-reduced-motion: reduce) {
  .rl-ms__bar i { transition: none; }
  .rl-app .rl-bar, .rl-app .rl-toolbar, .rl-app .rl-notice, .rl-app .rl-columns::after { transition: none; }
}
`;

// The sign-in page stands outside the shell, so it brings its own colours – the same tokens with the same fallbacks.
export const loginCss = /* css */ `
.rl-login { display: grid; place-items: center; min-height: 100%; padding: 24px; box-sizing: border-box; background: var(--aui-page, #f7f7f8); font-family: var(--aui-font, Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif); color: var(--aui-ink, rgba(0, 0, 0, 0.88)); }
.rl-login__card { display: flex; flex-direction: column; align-items: center; gap: 12px; width: 100%; max-width: 360px; padding: 32px 28px 28px; box-sizing: border-box; border-radius: var(--aui-radius-lg, 16px); background: var(--aui-surface, #ffffff); box-shadow: var(--aui-shadow-card, 0 0 0 0.5px rgba(0, 0, 0, 0.08), 0 1px 2px rgba(0, 0, 0, 0.06), 0 12px 32px -16px rgba(0, 0, 0, 0.18)); text-align: center; }
.rl-login__mark { display: grid; place-items: center; width: 36px; height: 36px; border-radius: 10px; background: var(--aui-primary, #111111); font-size: 16px; font-weight: 600; color: var(--aui-on-primary, #ffffff); }
.rl-login h1 { margin: 4px 0 0; font-size: 18px; font-weight: 600; letter-spacing: -0.2px; }
.rl-login p { margin: 0 0 8px; font-size: 13.5px; line-height: 21px; color: var(--aui-muted, rgba(0, 0, 0, 0.61)); }
:where(.dark, [data-theme="dark"]) .rl-login { background: var(--aui-page, #0f0f10); color: var(--aui-ink, rgba(255, 255, 255, 0.9)); }
:where(.dark, [data-theme="dark"]) .rl-login__card { background: var(--aui-surface, #1c1c1e); box-shadow: var(--aui-shadow-card, 0 0 0 0.5px rgba(255, 255, 255, 0.1), 0 12px 32px -16px rgba(0, 0, 0, 0.6)); }
:where(.dark, [data-theme="dark"]) .rl-login__mark { background: var(--aui-primary, #ffffff); color: var(--aui-on-primary, #111111); }
:where(.dark, [data-theme="dark"]) .rl-login p { color: var(--aui-muted, rgba(255, 255, 255, 0.62)); }
`;
