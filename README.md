# relentless-obs

Delivery-observability pipeline for the target repo. It pulls agent traces and scores from Langfuse and issues, pull requests and CI from GitHub into Postgres, which backs a Metabase dashboard.

The ingest runs on the same EC2 host as Postgres, Metabase and Caddy. GitHub deliveries hit `POST /hooks/github`. A single worker coalesces them and also polls every 5 minutes, because Langfuse does not send webhooks for traces or scores and GitHub does not retry a delivery that already returned 2xx. Nothing in this pipeline publishes Postgres.

## Layout

- `ingest/hook.py` – webhook receiver. Checks `X-Hub-Signature-256` over the raw body with `hmac.compare_digest`, then records a `refresh_requests` row and returns 202. It does not ingest inline.
- `ingest/worker.py` – one loop. `flock` plus a Postgres advisory lock, 30s coalesce, 5min fallback. Runs incremental ingest, then the deterministic scorer, then the judge.
- `ingest/ingest.py` – idempotent upsert into Postgres. `--incremental` fetches a GitHub delta and Langfuse observations/scores since the stored cursor (with overlap) and merges them into a snapshot on disk. Rows missing only from the delta are kept. `--full` replaces the snapshot, which is how a deleted issue or score is dropped.
- `ingest/run_ingest.sh` – manual one-shot (`python -m ingest.worker --once`). It does not touch security groups.
- Deterministic scorer (no model tokens). The fingerprint includes `growth_key(session, last observation timestamp, observation count)`, so a live session is recomputed when it grows.
- `scorer/eligibility.py` – call contract for both paths. `scorer/judge_runner.py` is the only code that can spend judge tokens, and only for a closed session whose `(session_id, sha256 of the judge prompt, JUDGE_MODEL)` key is not already stored. The score is written after the model returns. The judge grades the session's `apply_review_verdict` tool call (found by observation name), with the PR title/state and trace context; a session that never called it is skipped without a model call and does not count against `JUDGE_MAX_CALLS`. `JUDGE_ENABLED` defaults to false, so the first deploy does not call the model.
- `scorer/setup_reviewer_judge.py` – one-time Langfuse evaluator setup. Requires `JUDGE_MODEL` or `--model`.
- `ui/` – board UI service (`python -m ui.server`, stdlib HTTP like the hook). GitHub sign-in limited to a decider list, the board from Postgres, live updates over SSE, the issue panel and comments through GitHub. It serves the prebuilt front from `ui/web/dist`. API contract: `docs/board-ui/api-contract.md`.
- `ingest/board_signal.py` – milestones and the change signal (`board_signal` row plus `NOTIFY obs_board`) the ingest writes after a run that changed issues, PRs or milestones.
- `ingest/infra/` – Compose, Caddy, the S3 puller, cloud-init, backup and IAM examples.

A session is closed for the judge when its PR is merged or closed, or when no observation has arrived for 10 minutes (`JUDGE_IDLE_SECONDS`). Deterministic scores do not wait for that.

## Secrets

Values are never committed. On the host, `ingest/infra/render-env.sh` reads five Secrets Manager secrets by name (instance role) and writes three mode-`0600` files: `secrets.hook.env` (webhook secret and database), `secrets.worker.env` (database, read-only GitHub token, Langfuse, and judge settings) and `secrets.ui.env` (the board's own read-only database role `obs_ui`, read-only GitHub token, board sign-in app and decider list). The `obs_ui` password is not in Secrets Manager: `render-env.sh` generates it once on the host in `/opt/obs/ui-db.password` (mode `0600`).

| Env name | JSON keys | What it is |
|---|---|---|
| `OBS_SECRET_ID` | `PG_USER`, `PG_PASSWORD`, `PG_DB` | Database role for the dashboard, hook and worker. The board `ui` never receives it. |
| `LANGFUSE_SECRET_ID` | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | Langfuse project keys. Optional `OPENROUTER_API_KEY`. The value is a secret name, not the keys. |
| `GITHUB_TOKEN_SECRET_ID` | `GH_TOKEN` | Fine-grained **read-only** token for the single target repo (read on Actions, Contents, Commit statuses, Issues, Metadata and Pull requests). Fine-grained tokens cannot hold `Checks`, so the ingest and scorer derive CI only from commit statuses and Actions workflow runs of the head SHA and never request check runs; a SHA with neither is stored as `unknown`. |
| `GITHUB_WEBHOOK_SECRET_ID` | `GITHUB_WEBHOOK_SECRET` | HMAC secret for `X-Hub-Signature-256`. |
| `GITHUB_OAUTH_SECRET_ID` | `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `UI_DECIDER_IDS` | Board sign-in GitHub App (client id and secret only, no private key) and the comma-separated numeric GitHub account ids allowed in (`gh api users/<login> --jq .id`). A login is only displayed: it can be renamed and reused by someone else. The old `UI_DECIDER_LOGINS` key is ignored. Optional: when it is missing, hook and worker still deploy and the board answers 503. |

`LANGFUSE_SECRET_ID` can name a secret that already exists, including a shared Langfuse secret. `ingest/infra/build-user-data.sh` copies that name from the environment into the host config. If it is unset, the default stays `relentless-obs/langfuse`.

`GH_TOKEN` is not the credential that creates the webhook. Create the webhook as a repo admin from a browser or a separate admin token, and store only the HMAC secret in `GITHUB_WEBHOOK_SECRET_ID`. The admin token is not placed on this host. `JUDGE_MODEL` is configuration (`PROVIDER/MODEL_ID`), not a secret; no model id is hardcoded.

See `.env.example` for every variable. Placeholders only.

## Deploy

Releases are git archives of a reviewed `main` SHA. A timer on the host reads `s3://RELEASE_BUCKET/RELEASE_PREFIX/current` every 2 minutes. The object is `{"sha":"<40 hex>","sha256":"<64 hex>"}`. When `sha` changes, the timer downloads `releases/<sha>.tar.gz`, refuses the install if the sha256 does not match, unpacks to `/opt/obs/releases/<sha>`, and atomically points `/opt/obs/current` at it. It restarts only the `hook`, `worker` and `ui` containers, and reloads Caddy only when `Caddyfile` changed. It keeps the previous unpacked tree so pointing `current` back at the old SHA rolls back. It never runs `docker compose down` and never passes `--volumes`.

The compose project name is `obs` and the database volume is `pgdata` (`obs_pgdata`). Do not rename either.

Metabase is pinned to `v0.65.10`, the version already running on the host. Never pin Metabase below the version currently running there. A newer Metabase migrates its application database, and an older image refuses to start.

**Write access to `current` or `releases/*` is code execution on this host.** Only the deploy principal gets `s3:PutObject` there. The instance role gets `s3:GetObject` on the prefix and does **not** get `s3:PutObject` on `current` or `releases/*`.

Accepted deviation: the instance role also has `s3:PutObject` on `backups/*` only. That is required so the pre-deploy `pg_dump` for AC-9 can be uploaded. It is not permission to publish a release. Example policies, placeholders only:

- `ingest/infra/iam-policy.example.json` – instance role. Replace `REGION`, `ACCOUNT_ID`, `SUFFIX` (the 6 characters AWS appends to a secret ARN), `RELEASE_BUCKET`, `RELEASE_PREFIX`.
- `ingest/infra/iam-deploy-policy.example.json` – the principal that publishes bundles.

### 1. Publish a bundle

The bundle an operator uploads is the CI artifact built on push to `main` for that exact SHA (`release-bundle` job, artifact `obs-release`, kept 30 days). Do not pack a tree on a laptop. Pull requests only check that `pack-release.sh` reproduces its own sha256; they do not publish. Once `ui/web/package-lock.json` is committed, CI runs `npm ci`, `npm run typecheck` and `npm run build` in `ui/web` before packing, and `pack-release.sh` appends `ui/web/dist` to the archive (fixed owner, mode, order and mtime, so the bytes are reproducible). If `ui/web/package.json` is tracked and the build is missing, packing fails.

```bash
SHA=<40 hex of the main commit>
RUN_ID=$(gh run list --branch main --workflow ci.yml --json databaseId,headSha,conclusion \
  --jq '.[] | select(.headSha=="'"$SHA"'" and .conclusion=="success") | .databaseId' | head -n 1)
gh run download "$RUN_ID" -n obs-release -D dist
(cd dist && sha256sum -c "obs-${SHA}.sha256")
python3 -c 'import json,sys; d=json.load(open("dist/current")); assert d["sha"]==sys.argv[1] and d["sha256"]' "$SHA"
aws s3 cp "dist/obs-${SHA}.tar.gz" "s3://RELEASE_BUCKET/RELEASE_PREFIX/releases/${SHA}.tar.gz"
aws s3 cp dist/current "s3://RELEASE_BUCKET/RELEASE_PREFIX/current"
```

Every redeploy, including a hotfix, uses this same path: the `obs-release` artifact of the successful push run for that main SHA, fetched with `gh run download` and checked with `sha256sum -c` before upload. Never upload a tree packed on the host, a laptop or any other machine. A redeploy needs no stop/start: the timer restarts `hook`, `worker` and `ui` and reloads Caddy when `Caddyfile` changed.

Rollback is the same download-and-upload for the previous main SHA. Leave the old tarball in `releases/`. The host keeps the last three applied trees.

### 2. One-time bootstrap (stop/start)

The host has no SSH key and no SSM shell. Cloud-init installs the timer. Do this only after the checks in AC-9.

```bash
export OBS_RELEASE_BUCKET=RELEASE_BUCKET
export OBS_RELEASE_PREFIX=obs
export AWS_REGION=us-east-2
export GITHUB_REPO=OWNER/REPO
export JUDGE_MODEL=PROVIDER/MODEL_ID
bash ingest/infra/build-user-data.sh > /tmp/user-data.mime
base64 -w0 /tmp/user-data.mime > /tmp/user-data.b64
aws ec2 stop-instances --instance-ids i-INSTANCE_ID
aws ec2 wait instance-stopped --instance-ids i-INSTANCE_ID
aws ec2 modify-instance-attribute --instance-id i-INSTANCE_ID --attribute userData --value file:///tmp/user-data.b64
aws ec2 start-instances --instance-ids i-INSTANCE_ID
```

The MIME sets `scripts-user` to `always` and includes a boothook, so a later stop/start runs the same idempotent script. The script installs Docker if needed, writes `/opt/obs/config.env` from the placeholders above, installs `obs-deploy.timer` (2 minutes) and `obs-backup.timer` (daily), and runs the puller once.

Cloud-init caches user-data on the root volume. If this host has already booted, a stop/start may not execute the new document until that cache is cleared, and there is no shell here to clear it. After start, prove the hook is up (AC-1). If `POST /hooks/github` is not 401:

1. Stop the instance. Do not terminate it.
2. Detach the root volume (do not delete it). Attach it to a helper instance in the same AZ.
3. Mount it and remove `/var/lib/cloud/instance/sem/config_scripts_user`, `/var/lib/cloud/instances/*/sem/config_scripts_user`, and `/var/lib/cloud/instance/obj.pkl` so the new user-data is read.
4. Detach, reattach as the root device of the original instance, and start that same instance.

That procedure does not replace the instance and does not replace the volume.

The first pull on a host that does not yet have `/opt/obs/.bootstrapped` runs `pg_dump` and uploads `s3://RELEASE_BUCKET/RELEASE_PREFIX/backups/pre-bootstrap-<stamp>.sql.gz` **before** it starts compose. If Postgres is already running and the upload fails, the script exits and does not recreate containers. Later deploys only restart `hook`, `worker` and `ui`. The daily timer uploads `backups/pg-<stamp>.sql.gz` the same way.

`HOST` is derived from the instance public address (Elastic IP, so it survives stop/start) and is not printed.

### 3. GitHub webhook (not created by this repo)

In the target repo settings, add a webhook:

- Payload URL: `https://<the Metabase hostname>/hooks/github`
- Content type: `application/json`
- Secret: the value stored in `GITHUB_WEBHOOK_SECRET_ID`
- Events: Issues, Pull requests, Issue comments, Labels
- SSL verification: on

Use an admin session for this step. Do not put that credential in Secrets Manager.

### 4. Board UI (not created by this repo)

The board is served at `https://board.<HOST>` (a separate host name, so its cookies and origin never mix with Metabase). Caddy sends that host only to `ui:8090`; `/hooks/github` and Metabase are unchanged. Before the first deploy that should open it:

1. A GitHub App for sign-in (a repo admin, from a browser): callback URL `https://board.<HOST>/auth/callback`; repository permissions Issues read and write, Metadata read; no webhook; "Expire user authorization tokens" **on** (required: the board refuses a sign-in whose token has no expiry, and the session never outlives the token); install it on the target repo only. Generate a client secret. Do not create a private key for this host.
2. `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET` and `UI_DECIDER_IDS` (numeric account ids) in the secret named by `GITHUB_OAUTH_SECRET_ID` (default `relentless-obs/github-oauth`). The app and this secret already exist (created on 2026-12-24). Still missing: `secretsmanager:GetSecretValue` on the instance role for that secret's exact ARN, as in `iam-policy.example.json` (`arn:aws:secretsmanager:REGION:ACCOUNT_ID:secret:GITHUB_OAUTH_SECRET-SUFFIX`), not a wildcard over `relentless-obs/*`.
3. Keep `GH_TOKEN` a fine-grained, read-only token for the target repo only. The board reads issues with it, so anything else it can read is exposed to every decider.
4. Database check, once per host, before the first deploy that should open the board (see "Database role" below): run the read-only audit, and only if it shows no other login role depends on them, take `CONNECT` and `TEMPORARY` away from `PUBLIC`. Until then the deploy refuses `obs_ui` and keeps `ui` stopped.
5. Publish a release as usual. The next pull checks the `obs_ui` database role and, only if the check passes, gives it its password and restarts `ui` with the new env file. Nobody creates the database user by hand.

Who gets in. A sign-in is accepted only when the account id is in `UI_DECIDER_IDS`, the account is not a bot, and the person's own token can read the target repo. The board checks that repo access again with the person's token once the last confirmation is 60 seconds old, and reads nothing for that session until GitHub answers. One check runs per session; every request of that session, the one that started it included, waits for its result at most 20 seconds in total, then gets 503 `github_unavailable` (the check goes on in the background; one GitHub call can take up to 15 seconds per network step). Once the result is in, the board reads the clock and the session again. Revoking the app's authorization on GitHub, removing the person from the repo, or signing out meanwhile ends the session (401, also for the requests that waited). Only when the check itself failed to reach GitHub does the session keep working, while that failure comes less than 5 minutes after the last confirmation (measured when the failure is known, not when the check started); the next attempt comes at most every 10 seconds counted from the failure; after that the board answers 503 until GitHub answers again. Expired sessions are removed every minute.

Database role. `ui` connects as `obs_ui`: it can log in to the `obs` database and `SELECT` from `issues`, `prs`, `milestones`, `ingest_log` and `board_signal` only. It cannot write, cannot create objects or temporary tables, and cannot connect to any other database (`metabase`, `postgres`, `template1`). The role is defined in `ingest/schema.py`.
- Each deploy (`deploy-pull.sh` through `ingest/infra/ui_db_role.py`) first turns `obs_ui`'s login off and ends its sessions. Then, in one transaction, it removes everything granted to the role directly or through group membership (an `obs_ui` that already exists with too many privileges included), checks the role's effective privileges, including what `PUBLIC` grants, and only then sets its login and password (Postgres gets a SCRAM verifier only). If the check finds anything, or cannot run (Postgres down, role script or password file missing), the transaction rolls back and the log says `ui database role failed: obs_ui refused: <what>` (or why it could not run). Then, in this order: `ui` is stopped; `obs_ui`'s login is turned off again in a step of its own that needs neither the role script nor the password file, and read back (`obs_ui sign-in is off (read back: false)`, or `could not be confirmed off` with what was read; then a `/opt/obs/ui-login-pending` marker makes every later run turn it off again first, until it reads back off); only then do `hook` and `worker` restart. The rest of the stack runs and the board answers with a proxy error until a check passes.
- Every schema migration (hook and worker start) applies the same restrictions, in a transaction of its own after the common migration is committed, and never raises: if the check fails or the block errors, it turns `obs_ui`'s login off in separate statements, reads it back and logs the result; only a deploy turns it back on.
- `PUBLIC` cannot be refused to one role, so a fresh Postgres fails the check (`PUBLIC` may connect to every database and create temporary tables in `obs`). Each deploy therefore runs `ui_db_role.py --restrict-public` right before the role SQL: it revokes `CONNECT, TEMPORARY` from `PUBLIC` on every other database and `TEMPORARY` on `obs`. No login role other than `obs_ui` relies on them: Metabase and the services sign in as the stack user, a superuser, which the change does not affect. Revert: `GRANT CONNECT, TEMPORARY ON DATABASE <name> TO PUBLIC` per database. Before that, the deploy runs `ui_db_role.py --audit` (read-only: non-superuser login roles, the databases they can reach, their sessions), writes it to the log (`audit ...` lines, plus `login role <name> loses CONNECT on database <db>` for each role that only had `PUBLIC`'s grant) and to `/var/backups/obs/ui-db-audit-<sha>-<time>.txt`, uploaded to `backups/` in the release bucket. The audit never blocks the deploy; nothing to run by hand on the host.
- If `obs_ui` passed its own privileges on to another role (`GRANT ... WITH GRANT OPTION` used by `obs_ui`), nothing revokes them: the migration of `hook` and `worker` logs `obs_ui restrictions not applied` and keeps going (webhook and ingest are not affected), the role cannot sign in, and the deploy refuses it with `obs_ui refused: it granted its privileges on to other roles`. Revoke those grants by hand, as `obs_ui`: `SET ROLE obs_ui; REVOKE <privilege> ON <table> FROM <role>; RESET ROLE;`.
- Recovery after a refusal or a failed apply, with no republish:
  1. Fix what the deploy log names (for example the grants in the previous point).
  2. Wait for the timer (2 minutes). `/opt/obs/ui-checked` holds the SHA whose `ui` passed the check and started; while it differs from `/opt/obs/applied-sha`, every run checks the role again for that same SHA and starts `ui` once it passes (`ui started for <sha>`). Nothing else restarts.
  3. A failed apply (for example `hook` and `worker` failed to restart) leaves `current` and `applied-sha` on the previous release with `ui` stopped; the next run applies the same SHA again.
  4. A `ui` stopped by hand after it passed stays stopped (the SHA is already checked) until the next release.
- Installer upgrade and rollback. `/opt/obs/bin/deploy-pull.sh` is now a short launcher; the logic is `ingest/infra/deploy-core.sh`, and a verified release whose `deploy-core.sh` differs from the running one is applied by its own copy. The installer the host runs today (`3e18ccb`) copies the new launcher over itself, restarts `hook` and `worker` and records the SHA without a role check, as before, and exits 0 (if its apply fails, it puts back the old `current` but leaves the new release unpacked in `/opt/obs/releases/<sha>`, where the launcher finds `deploy-core.sh`); the next timer run is the new logic, which sees the unchecked SHA, checks `obs_ui` and starts `ui`. Rolling back to a release without `deploy-core.sh` first stops `ui` (its compose file may not define it) and turns `obs_ui`'s login off, then runs that release's own installer. Files in `/opt/obs/bin` and the systemd units are now replaced by rename, so a running script never reads the new bytes.
- `tests/test_ui_db_role.py` proves all of this against a real Postgres 16, including an `obs_ui` that already has write grants, group membership, `CREATEDB`, column grants and per-database settings, and privileges that reach it only through `PUBLIC`.

Limits. Caddy gives a client 10 seconds to send request headers. `ui` checks the session, `Origin` and CSRF token before it reads a request body, gives the body 15 seconds (408 after that), accepts at most `UI_MAX_CONNECTIONS` (default 128) connections at once and answers 503 with `Retry-After` beyond that. The host uses the defaults; `UI_ACCESS_RECHECK_SECONDS` (15 to 240) and `UI_MAX_CONNECTIONS` (8 to 1024) are `ui` environment settings for a local run.

What is kept where. In memory only: sessions and each person's GitHub token (a restart signs everyone out; the token never reaches the browser or the disk). On disk, mode `0600`, readable only by root and the `ui` container: `/opt/obs/secrets.ui.env` (database role, `GH_TOKEN`, sign-in app, decider ids) and `/opt/obs/ui-db.password`. In logs: method, path without the query string, and status only; no code, state, token, cookie or account name. Comments are posted with the signed-in user's token; reads use the read-only `GH_TOKEN`.

Revert: point `current` back at the previous SHA (the board disappears with it), or remove the `GITHUB_OAUTH_SECRET_ID` secret values so `ui` answers 503. To keep the board off by hand: `docker compose -p obs --project-directory /opt/obs/compose stop ui`. The new columns (`issues.milestone_number`, `issues.updated_at`, `issues.labels_json`) and tables (`milestones`, `board_signal`) are additive and can stay; `labels_json` holds the exact label list, while `issues.labels` stays the comma-joined text Metabase reads. The `obs_ui` role can stay (nothing else uses it) or be dropped as the stack user: `REASSIGN OWNED BY obs_ui TO <stack user>; DROP OWNED BY obs_ui; DROP ROLE obs_ui;`, then delete `/opt/obs/ui-db.password`.

## Proving the acceptance criteria

Run the SQL in `ingest/infra/row-counts.sql` from the Metabase SQL editor (the operators' path; it does not need a host shell). `ingest/infra/row-counts.sh` is the same query via `docker exec` for someone who is already on the box. Each deploy also writes that result, one `table count` per line, to `s3://RELEASE_BUCKET/RELEASE_PREFIX/backups/rowcounts-<sha>-pre-<UTC timestamp>.txt` and `...-post-....txt`. A failed upload is logged and does not stop the deploy.

- **AC-1.** `curl -s -o /dev/null -w '%{http_code}\n' -X POST "https://<Metabase hostname>/hooks/github"` returns `401`. In Metabase, `SELECT count(*) FROM refresh_requests` is unchanged. Repeat with a wrong `X-Hub-Signature-256`. Unit coverage: `tests/test_hook.py`.
- **AC-2.** Deliver a real `issues` or `pull_request` event (GitHub's redelivery button is fine). Within 2 minutes the issue or PR row is visible in Metabase. This check is GitHub data only. The worker waits about 30 seconds to coalesce, then upserts. Langfuse freshness is AC-4.
- **AC-3.** Redeliver the same `X-GitHub-Delivery`: still one `refresh_requests` row (`delivery_id` is unique) and the second response is 202. Send 10 events in a few seconds and count `SELECT count(*) FROM ingest_runs WHERE started_at > now() - interval '10 minutes'`. Expect at most 2 (one run already in progress, plus one coalesced follow-up). Unit coverage: `tests/test_coalesce.py`.
- **AC-4.** With no new GitHub event, write a Langfuse score. The worker's fallback is 5 minutes, so the `scores` row is in Metabase within 6 minutes.
- **AC-5.** From outside the VPC, a connection to port 5432 on the instance is refused. `aws ec2 describe-security-groups` shows no ingress on 5432. Compose has no `5432:5432` publish. `aws iam simulate-principal-policy` on the instance role allows `secretsmanager:GetSecretValue` only for the five ARNs in the example policy, allows `s3:PutObject` only on `backups/*`, and denies `s3:PutObject` on `current` and `releases/*`.
- **AC-6.** `gitleaks detect` is clean. `.env.example` and the IAM examples are placeholders (`ACCOUNT_ID`, `REGION`, `SUFFIX`, `RELEASE_BUCKET`, `OWNER/REPO`, `PROVIDER/MODEL_ID`).
- **AC-7.** Disable the external poller (delete its cron). `ingest/run_ingest.sh` no longer authorizes security-group ingress. New `ingest_runs` rows with `reason` `webhook` or `fallback` continue to appear from the on-host worker.
- **AC-8.** A worker cycle with no newly closed session logs `judge_calls=0 judge_tokens=0` from `scorer/judge_runner.py`. Open sessions are still deterministic-scored when their growth key changes, and that path does not call the model. Unit coverage: `tests/test_eligibility.py`.
- **AC-10.** Only `POST /hooks/github` reaches the hook. Metabase login (`POST /api/session`) and query POSTs (`/api/dataset`, `/api/card/<id>/query`) succeed through Caddy, a POST to any other path never returns the hook's `{"error": "not found"}`, and a request body never appears in another response. The hook drains an unwanted body (up to its size limit) and closes the connection on every 4xx it sends before reading the body. A signed delivery to `/hooks/github` still returns 202. Unit coverage: `tests/test_caddy_routing.py` (runs `caddy adapt` and real Caddy against stub upstreams) and `tests/test_hook_connection.py`.
- **AC-9.** A deploy must not lose Postgres data.
  - Before any stop/start, confirm the root volume will not be deleted:

    ```bash
    aws ec2 describe-instances --instance-ids i-INSTANCE_ID \
      --query 'Reservations[].Instances[].BlockDeviceMappings[].Ebs.{Device:DeviceName,VolumeId:VolumeId,DeleteOnTermination:DeleteOnTermination}'
    ```

    `DeleteOnTermination` on the root device must be `false`. Take an EBS snapshot of that volume as well.
  - Save the Metabase result of `row-counts.sql` (issues, prs, runs, scores, traces).
  - After the bootstrap start, confirm `s3://RELEASE_BUCKET/RELEASE_PREFIX/backups/pre-bootstrap-*.sql.gz` exists (`aws s3 ls s3://RELEASE_BUCKET/RELEASE_PREFIX/backups/`). That object is the `pg_dump` the puller takes before it touches containers. If Postgres was not running yet, the log says the dump was skipped.
  - Run `row-counts.sql` again. The five counts match the saved result.
  - Publish a second SHA (or roll the pointer back). The puller restarts only `hook`, `worker` and `ui`. Run `row-counts.sql` again; the counts still match. `obs_pgdata` is the same volume.

## Local checks

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
HOST=placeholder.example caddy validate --config ingest/infra/Caddyfile --adapter caddyfile
```

CI runs those, plus `bash -n` on the shell scripts, ruff (syntax errors only) and gitleaks.
