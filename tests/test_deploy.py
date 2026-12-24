"""Release puller: sha256 refusal, hook/worker/ui-only restart, rollback keeps the previous tree."""
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
INFRA = ROOT / 'ingest' / 'infra'
SHA_A = 'a' * 40
SHA_B = 'b' * 40
# The installer of 3e18ccb, byte for byte: what /opt/obs/bin/deploy-pull.sh is on the host.
BASE_INSTALLER = ROOT / 'tests' / 'fixtures' / 'deploy-pull-3e18ccb.sh'


def _write(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix='obs-deploy-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        self.docker_log = self.tmp / 'docker.log'
        self.docker_stdin = self.tmp / 'docker.stdin'
        self.aws_log = self.tmp / 'aws.log'
        self._fake_aws()
        self._fake_docker()
        stage = self.stage = self.tmp / 'stage'
        target = stage / 'ingest' / 'infra'
        target.mkdir(parents=True)
        for name in (
            'Caddyfile', 'docker-compose.yml', 'Dockerfile', 'init-metabase-db.sql',
            'deploy-pull.sh', 'deploy-core.sh', 'render-env.sh', 'backup-db.sh', 'row-counts.sh', 'row-counts.sql',
            'obs-deploy.service', 'obs-deploy.timer', 'obs-backup.service', 'obs-backup.timer',
            'ui_db_role.py',
        ):
            shutil.copy(INFRA / name, target / name)
        shutil.copy(ROOT / 'ingest' / 'schema.py', stage / 'ingest' / 'schema.py')
        (stage / 'requirements.txt').write_text('psycopg2-binary\n')
        self.tarball = self.tmp / 'release.tar.gz'
        subprocess.check_call(['tar', '-czf', str(self.tarball), '-C', str(stage), '.'])
        self.digest = subprocess.check_output(['sha256sum', str(self.tarball)], text=True).split()[0]
        self.pointer = self.tmp / 'current.json'

    def _fake_aws(self):
        script = self.bin / 'aws'
        script.write_text(textwrap.dedent('''\
            #!/bin/bash
            set -euo pipefail
            printf '%s\\n' "$*" >> "$AWS_LOG"
            if [ "${1:-}" = "s3" ] && [ "${2:-}" = "cp" ]; then
              src=$3
              dest=$4
              if [[ "$src" == */current ]]; then
                cp "$POINTER_FILE" "$dest"
                exit 0
              fi
              if [[ "$src" == *.tar.gz ]]; then
                cp "$TARBALL_FILE" "$dest"
                exit 0
              fi
              if [[ "$dest" == *"/backups/ui-db-audit-"* ]]; then
                mkdir -p "$ROWCOUNT_DIR"
                cp "$src" "$ROWCOUNT_DIR/$(basename "$dest")"
                exit 0
              fi
              if [[ "$dest" == *"/backups/rowcounts-"* ]]; then
                if [ "${AWS_ROWCOUNT_FAIL:-}" = 1 ]; then
                  echo "rowcount upload refused" >&2
                  exit 1
                fi
                mkdir -p "$ROWCOUNT_DIR"
                cp "$src" "$ROWCOUNT_DIR/$(basename "$dest")"
                exit 0
              fi
              echo "unexpected s3 cp $src" >&2
              exit 1
            fi
            if [ "${1:-}" = "secretsmanager" ]; then
              id=""
              prev=""
              for arg in "$@"; do
                if [ "$prev" = "--secret-id" ]; then id=$arg; fi
                prev=$arg
              done
              case "$id" in
                *stack*) printf '%s\\n' '{"PG_USER":"pguser","PG_PASSWORD":"pg-password-placeholder","PG_DB":"pgdb"}' ;;
                *langfuse*) printf '%s\\n' '{"LANGFUSE_PUBLIC_KEY":"public-key-placeholder","LANGFUSE_SECRET_KEY":"secret-key-placeholder","LANGFUSE_HOST":"https://langfuse.example"}' ;;
                *github-readonly*) printf '%s\\n' '{"GH_TOKEN":"readonly-token-placeholder"}' ;;
                *webhook*) printf '%s\\n' '{"GITHUB_WEBHOOK_SECRET":"webhook-secret-placeholder"}' ;;
                *github-oauth*)
                  if [ "${FAKE_OAUTH:-}" != 1 ]; then echo "secret not found" >&2; exit 1; fi
                  printf '%s\\n' '{"GITHUB_OAUTH_CLIENT_ID":"client-id-placeholder","GITHUB_OAUTH_CLIENT_SECRET":"client-secret-placeholder","UI_DECIDER_IDS":"1001, 1002"}' ;;
                *legacy-oauth*)
                  printf '%s\\n' '{"GITHUB_OAUTH_CLIENT_ID":"client-id-placeholder","GITHUB_OAUTH_CLIENT_SECRET":"client-secret-placeholder","UI_DECIDER_LOGINS":"Alice, bob"}' ;;
                *) echo "unknown secret" >&2; exit 1 ;;
              esac
              exit 0
            fi
            echo "unexpected aws invocation" >&2
            exit 1
            '''))
        script.chmod(0o755)

    def _fake_docker(self):
        script = self.bin / 'docker'
        script.write_text(textwrap.dedent('''\
            #!/bin/bash
            printf '%s\\n' "$*" >> "$DOCKER_LOG"
            if [ "${1:-}" = "ps" ]; then
              if [ -n "${DOCKER_PS_AFTER_UP:-}" ] && ! grep -q ' up -d' "$DOCKER_LOG"; then
                exit 0  # a fresh host: postgres runs once compose has started it
              fi
              if [ -n "${DOCKER_PS_ID:-}" ]; then
                printf '%s\n' "$DOCKER_PS_ID"
              fi
              exit 0
            fi
            if [ "${1:-}" = "exec" ]; then
              if [ "${2:-}" = "-i" ]; then
                input=$(cat)
                printf -- '--- %s\n%s\n' "$*" "$input" >> "$DOCKER_STDIN_LOG"
                if [ -n "${DOCKER_ROLE_REFUSE:-}" ] && [[ "$input" == *"WITH LOGIN PASSWORD"* ]]; then
                  # What psql prints on a refusal; a syntax error would echo the statement too.
                  verifier=$(printf '%s\n' "$input" | grep -o "SCRAM-SHA-256[^']*")
                  printf '%s\n' "psql:<stdin>:130: ERROR:  obs_ui refused: $DOCKER_ROLE_REFUSE" \
                    "CONTEXT:  PL/pgSQL function inline_code_block line 120 at RAISE" \
                    "LINE 1: ALTER ROLE obs_ui WITH LOGIN PASSWORD '$verifier';" >&2
                  exit 3
                fi
                if [[ "$input" == *"Login roles that are not superusers"* ]]; then
                  printf '%s\n' "Login roles that are not superusers (obs_ui excluded), per database:" ${DOCKER_AUDIT_ROWS:+"$DOCKER_AUDIT_ROWS"}
                  exit 0
                fi
                if [[ "$input" == *"rolcanlogin::text"* ]]; then
                  printf '%s\n' "${DOCKER_UI_LOGIN:-false}"  # the sign-in read-back
                  exit 0
                fi
              fi
              printf '%s\n' "issues 4" "prs 1" "runs 2" "scores 3" "traces 5"
              exit 0
            fi
            if [ -n "${DOCKER_FAIL_SUBSTR:-}" ] && [[ "$*" == *"$DOCKER_FAIL_SUBSTR"* ]]; then
              exit 1
            fi
            exit 0
            '''))
        script.chmod(0o755)

    def _env(self, root):
        env = os.environ.copy()
        env['PATH'] = str(self.bin) + os.pathsep + env.get('PATH', '')
        env.update({
            'OBS_ROOT': str(root),
            'OBS_CONFIG': str(root / 'config.env'),
            'OBS_DEPLOY_LOG': str(root / 'deploy.log'),
            'OBS_RELEASE_BUCKET': 'release-bucket-placeholder',
            'OBS_RELEASE_PREFIX': 'obs',
            'AWS_REGION': 'us-east-2',
            'OBS_SKIP_IMDS': '1',
            'OBS_SKIP_SYSTEMCTL': '1',
            'OBS_SYSTEMD_DIR': str(root / 'systemd'),
            'POINTER_FILE': str(self.pointer),
            'TARBALL_FILE': str(self.tarball),
            'AWS_LOG': str(self.aws_log),
            'DOCKER_LOG': str(self.docker_log),
            'DOCKER_STDIN_LOG': str(self.docker_stdin),
            'ROWCOUNT_DIR': str(self.tmp / 'rowcounts'),
            'OBS_BACKUP_DIR': str(self.tmp / 'host-backups'),
        })
        return env

    def _config(self, root):
        root.mkdir(parents=True, exist_ok=True)
        (root / 'config.env').write_text(textwrap.dedent('''\
            AWS_REGION=us-east-2
            OBS_RELEASE_BUCKET=release-bucket-placeholder
            OBS_RELEASE_PREFIX=obs
            OBS_SECRET_ID=relentless-obs/stack
            LANGFUSE_SECRET_ID=relentless-obs/langfuse
            GITHUB_TOKEN_SECRET_ID=relentless-obs/github-readonly
            GITHUB_WEBHOOK_SECRET_ID=relentless-obs/github-webhook
            GITHUB_OAUTH_SECRET_ID=relentless-obs/github-oauth
            GITHUB_REPO=OWNER/REPO
            JUDGE_MODEL=PROVIDER/MODEL_ID
            HOST=placeholder.example
            '''))

    def _point(self, sha, digest=None):
        self.pointer.write_text(json.dumps({'sha': sha, 'sha256': digest if digest is not None else self.digest}))

    def _run(self, root):
        return subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')],
            env=self._env(root),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_sha256_mismatch_refuses_and_leaves_current_alone(self):
        root = self.tmp / 'root-mismatch'
        self._config(root)
        self._point(SHA_A, 'c' * 64)
        result = self._run(root)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('sha256 mismatch', result.stderr)
        self.assertFalse((root / 'current').exists())
        self.assertNotIn('pg-password-placeholder', result.stdout + result.stderr)
        self.assertNotIn('readonly-token-placeholder', result.stdout + result.stderr)

    def test_release_restarts_only_hook_worker_and_ui_and_rolls_back(self):
        root = self.tmp / 'root-ok'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        first = self._run(root)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        docker = self.docker_log.read_text()
        # Postgres is not running in this fake, so the role cannot be checked: the ui
        # stays stopped and the rest restarts.
        self.assertIn('up -d --no-deps --force-recreate hook worker\n', docker)
        self.assertNotIn('hook worker ui', docker)
        self.assertIn(' stop ui\n', docker)
        self.assertNotIn(' down', ' ' + docker)
        self.assertNotIn('--volumes', docker)
        hook_env = (root / 'secrets.hook.env').read_text()
        worker_env = (root / 'secrets.worker.env').read_text()
        self.assertIn('GITHUB_WEBHOOK_SECRET=webhook-secret-placeholder', hook_env)
        self.assertNotIn('GH_TOKEN', hook_env)
        self.assertNotIn('LANGFUSE', hook_env)
        self.assertIn('GH_TOKEN=readonly-token-placeholder', worker_env)
        self.assertIn('LANGFUSE_SECRET_KEY=secret-key-placeholder', worker_env)
        self.assertNotIn('GITHUB_WEBHOOK_SECRET', worker_env)
        self.assertIn('JUDGE_ENABLED=false', worker_env)
        self.assertNotIn('readonly-token-placeholder', first.stdout + first.stderr)
        self.assertEqual(stat.S_IMODE((root / 'secrets.hook.env').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((root / 'secrets.worker.env').stat().st_mode), 0o600)
        # No login app yet: the ui env file still exists (compose needs it) and the
        # deploy goes on; the ui then serves 503 until the secret is created.
        ui_env = (root / 'secrets.ui.env').read_text()
        self.assertEqual(stat.S_IMODE((root / 'secrets.ui.env').stat().st_mode), 0o600)
        self.assertIn('GH_TOKEN=readonly-token-placeholder', ui_env)
        # Its own database role, never the stack credential (superuser, also Metabase's).
        password_file = root / 'ui-db.password'
        ui_password = password_file.read_text().strip()
        self.assertEqual(stat.S_IMODE(password_file.stat().st_mode), 0o600)
        self.assertRegex(ui_password, r'^[A-Za-z0-9_-]{32,}$')
        self.assertIn('PG_USER=obs_ui\n', ui_env)
        self.assertIn('PG_PASSWORD=%s\n' % ui_password, ui_env)
        self.assertNotIn('pg-password-placeholder', ui_env)
        self.assertNotIn('pguser', ui_env)
        self.assertIn('PG_USER=pguser', hook_env)
        self.assertIn('PG_PASSWORD=pg-password-placeholder', worker_env)
        self.assertNotIn(ui_password, first.stdout + first.stderr + hook_env + worker_env)
        self.assertIn('ui database role: postgres not running', first.stderr)
        self.assertIn('the ui is not started until the database role check passes', first.stderr)
        self.assertIn('UI_PUBLIC_ORIGIN=https://board.placeholder.example', ui_env)
        self.assertNotIn('GITHUB_OAUTH_CLIENT_SECRET', ui_env)
        self.assertNotIn('GITHUB_WEBHOOK_SECRET', ui_env)
        self.assertNotIn('LANGFUSE', ui_env)
        self.assertNotIn('client-secret-placeholder', worker_env + hook_env)
        self.assertFalse((root / 'ui-checked').exists())
        lines_after_first = len(self.docker_log.read_text().splitlines())
        again = self._run(root)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)
        # Same SHA, ui never checked: only the role check runs again; nothing else restarts.
        self.assertIn('is applied but its ui has not passed the database role check; checking again', again.stderr)
        new_lines = self.docker_log.read_text().splitlines()[lines_after_first:]
        self.assertFalse(any('hook' in line or 'build' in line for line in new_lines), new_lines)
        self._point(SHA_B)
        second = self._run(root)
        self.assertEqual(second.returncode, 0, second.stderr)
        # The password is generated once and kept across deploys.
        self.assertEqual(password_file.read_text().strip(), ui_password)
        self.assertIn('PG_PASSWORD=%s\n' % ui_password, (root / 'secrets.ui.env').read_text())
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_B)
        self.assertTrue((root / 'releases' / SHA_A).is_dir())
        self._point(SHA_A)
        rolled = self._run(root)
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        self.assertTrue((root / 'releases' / SHA_B).is_dir())

    def test_ui_env_gets_login_app_and_deciders_when_the_secret_exists(self):
        root = self.tmp / 'root-oauth'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        env = self._env(root)
        env['FAKE_OAUTH'] = '1'
        result = subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')],
            env=env, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        ui_env = (root / 'secrets.ui.env').read_text()
        self.assertIn('GITHUB_OAUTH_CLIENT_ID=client-id-placeholder', ui_env)
        self.assertIn('GITHUB_OAUTH_CLIENT_SECRET=client-secret-placeholder', ui_env)
        self.assertIn('UI_DECIDER_IDS=1001,1002', ui_env)
        self.assertNotIn('UI_DECIDER_LOGINS', ui_env)
        self.assertNotIn('client-secret-placeholder', result.stdout + result.stderr)
        self.assertNotIn('client-secret-placeholder', (root / 'secrets.worker.env').read_text())
        self.assertNotIn('client-secret-placeholder', (root / 'secrets.hook.env').read_text())

    def test_old_login_list_is_not_carried_over(self):
        root = self.tmp / 'root-legacy'
        self._config(root)
        with open(root / 'config.env', 'a') as fh:
            fh.write('GITHUB_OAUTH_SECRET_ID=relentless-obs/legacy-oauth\n')
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        result = self._run(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        ui_env = (root / 'secrets.ui.env').read_text()
        self.assertNotIn('UI_DECIDER', ui_env)
        self.assertIn('UI_DECIDER_LOGINS is no longer read', result.stderr)

    def test_ui_role_gets_a_scram_verifier_not_the_password(self):
        root = self.tmp / 'root-role'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        result = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ui database role ok', result.stderr)
        password = (root / 'ui-db.password').read_text().strip()
        sent = self.docker_stdin.read_text()
        self.assertIn('CREATE ROLE obs_ui NOLOGIN', sent)
        # LOGIN off first (committed), then one transaction: restrict, check, LOGIN.
        order = [sent.index(m) for m in ('ALTER ROLE obs_ui NOLOGIN', 'pg_terminate_backend', '\nBEGIN;',
                                         "RAISE EXCEPTION 'obs_ui refused: %'", 'WITH LOGIN PASSWORD', '\nCOMMIT;')]
        self.assertEqual(order, sorted(order))
        self.assertRegex(sent, r"ALTER ROLE obs_ui WITH LOGIN PASSWORD 'SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+';")
        self.assertNotIn(password, sent)
        self.assertNotIn(password, result.stdout + result.stderr + self.docker_log.read_text())
        docker = self.docker_log.read_text().splitlines()
        role_at = max(i for i, line in enumerate(docker) if 'exec -i obs-postgres-1' in line and line.endswith('ON_ERROR_STOP=1 -q'))
        up_at = max(i for i, line in enumerate(docker) if 'up -d --no-deps --force-recreate hook worker ui' in line)
        self.assertLess(role_at, up_at)
        self.assertFalse(any(line.endswith('stop ui') for line in docker))
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)

    def test_a_refused_ui_role_keeps_the_ui_stopped_and_the_rest_running(self):
        root = self.tmp / 'root-refused'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        env['DOCKER_ROLE_REFUSE'] = 'CONNECT on database metabase, TEMPORARY on this database'
        result = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)  # the deploy itself goes on
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)
        self.assertIn('ui database role failed: obs_ui refused: CONNECT on database metabase, TEMPORARY on this database',
                      result.stderr)
        self.assertIn('the ui is not started until the database role check passes', result.stderr)
        docker = self.docker_log.read_text().splitlines()
        role_at = max(i for i, line in enumerate(docker) if 'exec -i obs-postgres-1' in line and line.endswith('ON_ERROR_STOP=1 -q'))
        up_at = max(i for i, line in enumerate(docker) if line.endswith('up -d --no-deps --force-recreate hook worker'))
        stop_at = max(i for i, line in enumerate(docker) if line.endswith('stop ui'))
        # The ui stops before hook and worker restart, then obs_ui's sign-in is turned
        # off on its own and read back.
        self.assertLess(role_at, stop_at)
        self.assertLess(stop_at, up_at)
        sent = self.docker_stdin.read_text()
        self.assertLess(sent.index("RAISE EXCEPTION 'obs_ui refused: %'"), sent.rindex('ALTER ROLE obs_ui NOLOGIN; END IF'))
        self.assertIn('rolcanlogin::text', sent.split('ALTER ROLE obs_ui NOLOGIN; END IF')[-1])
        self.assertIn('obs_ui sign-in is off (read back: false)', result.stderr)
        self.assertFalse((root / 'ui-checked').exists())
        self.assertFalse(any('hook worker ui' in line or line.endswith('--no-deps ui') for line in docker))
        password = (root / 'ui-db.password').read_text().strip()
        logged = result.stdout + result.stderr + (root / 'deploy.log').read_text()
        self.assertNotIn(password, logged)
        self.assertNotIn('SCRAM-SHA-256', logged)
        self.assertNotIn('LINE 1', logged)

    def test_the_deploy_audits_then_takes_public_away_before_the_role(self):
        root = self.tmp / 'root-public'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        env['DOCKER_AUDIT_ROWS'] = 'reporter metabase t t f t'
        self._point(SHA_A)
        result = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('audit reporter metabase t t f t', result.stderr)
        self.assertIn('audit: login role reporter loses CONNECT on database metabase (it came from PUBLIC)', result.stderr)
        self.assertIn('database audit uploaded backups/ui-db-audit-%s-' % SHA_A, result.stderr)
        self.assertTrue(list((self.tmp / 'rowcounts').glob('ui-db-audit-%s-*.txt' % SHA_A)))
        stdin = self.docker_stdin.read_text()
        audit_at = stdin.index('Login roles that are not superusers')
        revoke_at = stdin.index('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC')
        role_at = stdin.index('WITH LOGIN PASSWORD')
        self.assertLess(audit_at, revoke_at)
        self.assertLess(revoke_at, role_at)
        # Revokes and role SQL go to one psql run, so a refusal rolls back nothing of PUBLIC's change.
        block = stdin[stdin.rindex('--- ', 0, revoke_at):]
        self.assertIn('WITH LOGIN PASSWORD', block.split('\n--- ')[0])
        self.assertIn('ui database role ok', result.stderr)
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)

    def test_bootstrap_does_not_delete_volumes(self):
        root = self.tmp / 'root-boot'
        self._config(root)
        self._point(SHA_A)
        self.docker_log.write_text('')
        result = self._run(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        docker = self.docker_log.read_text()
        # Everything but the ui; the ui waits for its role check (no postgres in this fake).
        self.assertIn('up -d postgres metabase caddy hook worker\n', docker)
        self.assertIn(' stop ui\n', docker)
        self.assertNotIn('--no-deps ui', docker)
        self.assertNotIn(' down', ' ' + docker)
        self.assertNotIn('--volumes', docker)
        self.assertTrue((root / '.bootstrapped').is_file())
        self.assertIn('skip pre-bootstrap dump', result.stderr)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)

    def test_bootstrap_starts_the_ui_after_its_role_passes(self):
        root = self.tmp / 'root-boot-ui'
        self._config(root)
        self._point(SHA_A)
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        env['DOCKER_PS_AFTER_UP'] = '1'
        self.docker_log.write_text('')
        result = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                                check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        docker = self.docker_log.read_text().splitlines()
        rest_at = docker.index(next(l for l in docker if l.endswith('up -d postgres metabase caddy hook worker')))
        role_at = max(i for i, line in enumerate(docker) if 'exec -i obs-postgres-1' in line and line.endswith('ON_ERROR_STOP=1 -q'))
        ui_at = docker.index(next(l for l in docker if l.endswith('up -d --no-deps ui')))
        self.assertLess(rest_at, role_at)
        self.assertLess(role_at, ui_at)
        self.assertFalse(any(line.endswith('stop ui') for line in docker))

    def test_failed_apply_does_not_stick(self):
        root = self.tmp / 'root-fail'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        env = self._env(root)
        env['DOCKER_FAIL_SUBSTR'] = ' up -d'
        failed = subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')],
            env=env, text=True, capture_output=True, check=False)
        self.assertNotEqual(failed.returncode, 0, failed.stderr)
        self.assertFalse((root / 'applied-sha').exists())
        self.assertFalse((root / 'current').exists())
        retry = self._run(root)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)
        self.assertNotIn('already applied', retry.stderr)

    def test_second_deploy_exits_while_lock_is_held(self):
        root = self.tmp / 'root-lock'
        self._config(root)
        root.mkdir(parents=True, exist_ok=True)
        lock = root / 'deploy.lock'
        lock.touch()
        holder = subprocess.Popen(['flock', str(lock), 'sleep', '30'])
        self.addCleanup(holder.kill)
        for _ in range(50):
            probe = subprocess.run(['flock', '-n', str(lock), 'true'], check=False)
            if probe.returncode != 0:
                break
        held = self._run(root)
        self.assertEqual(held.returncode, 0, held.stderr)
        self.assertIn('another deploy is in progress', held.stderr)
        self.assertFalse(self.aws_log.exists())
        holder.terminate()

    def test_unsafe_tar_is_refused(self):
        import io
        import tarfile
        bad = self.tmp / 'bad.tar.gz'
        with tarfile.open(bad, 'w:gz') as archive:
            info = tarfile.TarInfo('../outside')
            payload = b'nope'
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        self.tarball = bad
        self.digest = subprocess.check_output(['sha256sum', str(bad)], text=True).split()[0]
        root = self.tmp / 'root-tar'
        self._config(root)
        self._point(SHA_A)
        result = self._run(root)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('unsafe archive path', result.stderr)
        self.assertFalse((root / 'applied-sha').exists())
        self.assertFalse((root / 'current').exists())

    def test_keeps_only_three_releases(self):
        root = self.tmp / 'root-keep'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        shas = [c * 40 for c in ('a', 'b', 'c', 'd')]
        for sha in shas:
            self._point(sha)
            result = self._run(root)
            self.assertEqual(result.returncode, 0, result.stderr)
        for sha in shas[1:]:
            self.assertTrue((root / 'releases' / sha).is_dir(), sha)
            self.assertTrue((root / 'releases' / (sha + '.tar.gz')).is_file(), sha)
        self.assertFalse((root / 'releases' / shas[0]).exists())
        self.assertFalse((root / 'releases' / (shas[0] + '.tar.gz')).exists())

    def test_row_counts_upload_and_failure_does_not_stop_deploy(self):
        root = self.tmp / 'root-counts'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        ok = subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')],
            env=env, text=True, capture_output=True, check=False)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        saved = list((self.tmp / 'rowcounts').glob('rowcounts-%s-*.txt' % SHA_A))
        kinds = sorted(path.name.split('-')[2] for path in saved)
        self.assertEqual(kinds, ['post', 'pre'])
        body = saved[0].read_text().splitlines()
        self.assertEqual(body, ['issues 4', 'prs 1', 'runs 2', 'scores 3', 'traces 5'])
        self.assertNotIn('pg-password-placeholder', saved[0].read_text())
        self.assertIn('row counts uploaded backups/rowcounts-%s-pre-' % SHA_A, ok.stderr)
        env['AWS_ROWCOUNT_FAIL'] = '1'
        self._point(SHA_B)
        failed_upload = subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')],
            env=env, text=True, capture_output=True, check=False)
        self.assertEqual(failed_upload.returncode, 0, failed_upload.stderr)
        self.assertIn('row count upload failed', failed_upload.stderr)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_B)

    # Releases of other shapes, and the installer of 3e18ccb (what the host runs today).

    def _package(self, name, change):
        stage = self.tmp / ('stage-' + name)
        shutil.copytree(self.stage, stage)
        change(stage / 'ingest' / 'infra')
        tarball = self.tmp / ('release-%s.tar.gz' % name)
        subprocess.check_call(['tar', '-czf', str(tarball), '-C', str(stage), '.'])
        return tarball, subprocess.check_output(['sha256sum', str(tarball)], text=True).split()[0]

    @staticmethod
    def _older(infra):
        """A release from before deploy-core.sh: its installer is 3e18ccb's, its compose has no ui."""
        shutil.copy(BASE_INSTALLER, infra / 'deploy-pull.sh')
        (infra / 'deploy-core.sh').unlink()
        compose = (infra / 'docker-compose.yml').read_text()
        head, rest = compose.split('\n  ui:\n', 1)
        (infra / 'docker-compose.yml').write_text(head + '\nvolumes:' + rest.split('\nvolumes:', 1)[1])

    def _use(self, package, *envs):
        self.tarball, self.digest = package
        for env in envs:
            env['TARBALL_FILE'] = str(self.tarball)

    def _run_installed(self, root, env=None):
        """As systemd does: the copy in $ROOT/bin, which a deploy may replace while it runs."""
        return subprocess.run(['bash', str(root / 'bin' / 'deploy-pull.sh')], env=env or self._env(root),
                              text=True, capture_output=True, check=False)

    def _docker_since(self, mark):
        return self.docker_log.read_text().splitlines()[mark:]

    def _mark(self):
        return len(self.docker_log.read_text().splitlines()) if self.docker_log.exists() else 0

    def test_launcher_stays_shorter_than_the_installer_it_replaces(self):
        self.assertLess((INFRA / 'deploy-pull.sh').stat().st_size, BASE_INSTALLER.stat().st_size)
        self.assertEqual(BASE_INSTALLER.stat().st_size, 10963)
        # Why: 3e18ccb's installer, given a deploy-pull.sh longer than itself, fails
        # after its own copy (the 127 seen in review; here the shell reads mid-file).
        root = self.tmp / 'root-long'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        (root / 'bin').mkdir()
        shutil.copy(BASE_INSTALLER, root / 'bin' / 'deploy-pull.sh')
        self._use(self._package('long', lambda infra: shutil.copy(infra / 'deploy-core.sh', infra / 'deploy-pull.sh')))
        self._point(SHA_A)
        self.assertNotEqual(self._run_installed(root).returncode, 0)

    def test_update_from_the_previous_installer_finishes_on_the_next_run(self):
        new = (self.tarball, self.digest)
        root = self.tmp / 'root-from-base'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        (root / 'bin').mkdir()
        shutil.copy(BASE_INSTALLER, root / 'bin' / 'deploy-pull.sh')
        self._use(self._package('older', self._older))
        self._point(SHA_A)
        before = self._run_installed(root)
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertNotIn('\n  ui:', (root / 'compose' / 'docker-compose.yml').read_text())
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        self._use(new, env)
        self._point(SHA_B)
        mark = self._mark()
        # 3e18ccb's installer copies the new deploy-pull.sh over itself and goes on.
        update = self._run_installed(root, env)
        self.assertEqual(update.returncode, 0, update.stderr)  # was 127 with a longer file
        self.assertEqual((root / 'bin' / 'deploy-pull.sh').read_bytes(), (INFRA / 'deploy-pull.sh').read_bytes())
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_B)
        self.assertFalse((root / 'ui-checked').exists())
        docker = self._docker_since(mark)
        self.assertTrue(any(line.endswith('up -d --no-deps --force-recreate hook worker') for line in docker))
        self.assertFalse(any(' ui' in line for line in docker), docker)
        # Next timer run: the launcher, then this release's logic, which checks the ui.
        mark = self._mark()
        settle = self._run_installed(root, env)
        self.assertEqual(settle.returncode, 0, settle.stderr)
        self.assertIn('checking again', settle.stderr)
        self.assertIn('ui database role ok', settle.stderr)
        docker = self._docker_since(mark)
        role_at = max(i for i, line in enumerate(docker) if 'exec -i' in line and line.endswith('ON_ERROR_STOP=1 -q'))
        ui_at = docker.index(next(line for line in docker if line.endswith('up -d --no-deps --force-recreate ui')))
        self.assertLess(role_at, ui_at)
        self.assertFalse(any('hook' in line for line in docker))
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_B)
        self.assertEqual((root / 'bin' / 'deploy-core.sh').read_bytes(), (INFRA / 'deploy-core.sh').read_bytes())
        mark = self._mark()
        idle = self._run_installed(root, env)
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertIn('already applied', idle.stderr)
        self.assertEqual(self._docker_since(mark), [])

    def test_a_failed_first_update_from_the_previous_installer_is_retried(self):
        new = (self.tarball, self.digest)
        root = self.tmp / 'root-from-base-fail'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        (root / 'bin').mkdir()
        shutil.copy(BASE_INSTALLER, root / 'bin' / 'deploy-pull.sh')
        self._use(self._package('older-fail', self._older))
        self._point(SHA_A)
        self.assertEqual(self._run_installed(root).returncode, 0)
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        env['DOCKER_FAIL_SUBSTR'] = 'build hook'
        self._use(new, env)
        self._point(SHA_B)
        # 3e18ccb's installer installs the launcher only, fails the build, puts back current.
        failed = self._run_installed(root, env)
        self.assertNotEqual(failed.returncode, 0, failed.stderr)
        self.assertFalse((root / 'bin' / 'deploy-core.sh').exists())
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        # Next timer run: the launcher finds the unpacked release and finishes the update.
        del env['DOCKER_FAIL_SUBSTR']
        retry = self._run_installed(root, env)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_B)
        self.assertEqual((root / 'bin' / 'deploy-core.sh').read_bytes(), (INFRA / 'deploy-core.sh').read_bytes())

    def test_rollback_to_an_older_release_and_forward_again(self):
        new = (self.tarball, self.digest)
        root = self.tmp / 'root-round-trip'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        self._point(SHA_A)
        first = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                               check=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)
        self._use(self._package('older', self._older), env)
        self._point(SHA_B)
        mark = self._mark()
        back = self._run_installed(root, env)
        self.assertEqual(back.returncode, 0, back.stderr)
        self.assertIn("has no deploy-core.sh; stopping the ui, then running that release's own installer", back.stderr)
        self.assertIn('obs_ui sign-in is off (read back: false)', back.stderr)
        docker = self._docker_since(mark)
        stop_at = docker.index(next(line for line in docker if line.endswith(' stop ui')))
        rest_at = docker.index(next(line for line in docker if line.endswith('up -d --no-deps --force-recreate hook worker')))
        self.assertLess(stop_at, rest_at)
        self.assertNotIn('\n  ui:', (root / 'compose' / 'docker-compose.yml').read_text())
        self.assertEqual((root / 'bin' / 'deploy-pull.sh').read_bytes(), BASE_INSTALLER.read_bytes())
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_B)
        self.assertFalse((root / 'ui-checked').exists())
        self._use(new, env)
        self._point(SHA_A)
        forward = self._run_installed(root, env)  # the older installer, replaced by the launcher as it runs
        self.assertEqual(forward.returncode, 0, forward.stderr)
        self.assertEqual((root / 'bin' / 'deploy-pull.sh').read_bytes(), (INFRA / 'deploy-pull.sh').read_bytes())
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)
        settle = self._run_installed(root, env)
        self.assertEqual(settle.returncode, 0, settle.stderr)
        self.assertIn('checking again', settle.stderr)
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)

    def test_the_target_release_logic_applies_it(self):
        def changed(infra):
            core = infra / 'deploy-core.sh'
            text = core.read_text().replace(
                'set -eEuo pipefail\n', 'set -eEuo pipefail\necho "target deploy logic ${OBS_DEPLOY_HANDOFF:-none}" >&2\n', 1)
            core.write_text(text)
        self._use(self._package('changed', changed))
        root = self.tmp / 'root-handoff'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        result = self._run(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("applying %s with that release's deploy logic" % SHA_A, result.stderr)
        self.assertIn('target deploy logic %s' % SHA_A, result.stderr)
        self.assertEqual(result.stderr.count('target deploy logic'), 1)
        fetched = [line for line in self.aws_log.read_text().splitlines() if 'releases/%s.tar.gz' % SHA_A in line]
        self.assertEqual(len(fetched), 1)  # verified once, reused by the hand-off
        self.assertIn('target deploy logic', (root / 'bin' / 'deploy-core.sh').read_text())
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)

    def test_missing_password_and_a_failed_restart_leave_the_ui_stopped(self):
        root = self.tmp / 'root-combined'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        self._point(SHA_A)
        ok = subprocess.run(['bash', str(INFRA / 'deploy-pull.sh')], env=env, text=True, capture_output=True,
                            check=False)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)
        # A release whose role script is missing (a failure before any SQL), and hook
        # and worker fail to restart.
        good = (self.tarball, self.digest)
        broken = dict(env, DOCKER_FAIL_SUBSTR='--force-recreate hook worker', DOCKER_UI_LOGIN='true')
        self._use(self._package('no-role-script', lambda infra: (infra / 'ui_db_role.py').unlink()), broken)
        self._point(SHA_B)
        mark = self._mark()
        failed = self._run_installed(root, broken)
        self.assertNotEqual(failed.returncode, 0, failed.stderr)
        self.assertIn('ui database role: script or password file missing', failed.stderr)
        # The sign-in is turned off without the password file and read back; here the
        # read-back says it is still on, and the log says so.
        self.assertIn('obs_ui sign-in could not be confirmed off (read back: true)', failed.stderr)
        self.assertTrue((root / 'ui-login-pending').exists())
        docker = self._docker_since(mark)
        stop_at = docker.index(next(line for line in docker if line.endswith(' stop ui')))
        off_at = max(i for i, line in enumerate(docker) if 'exec -i' in line and '-At' in line)
        rest_at = docker.index(next(line for line in docker if 'force-recreate hook worker' in line))
        self.assertLess(stop_at, off_at)
        self.assertLess(off_at, rest_at)
        self.assertIn('ALTER ROLE obs_ui NOLOGIN; END IF', self.docker_stdin.read_text().split('\n--- ')[-2])
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_A)
        self.assertFalse((root / 'ui-checked').exists())
        self._use(good, env)
        self._point(SHA_B)
        retry = self._run_installed(root, env)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        # The pending sign-in is turned off again first, then the release passes.
        self.assertIn('obs_ui sign-in still pending off from an earlier run; turning it off again', retry.stderr)
        self.assertFalse((root / 'ui-login-pending').exists())
        self.assertEqual((root / 'applied-sha').read_text().strip(), SHA_B)
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_B)

    def test_same_sha_is_checked_again_after_a_refusal_is_fixed(self):
        root = self.tmp / 'root-retry'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        env = self._env(root)
        env['DOCKER_PS_ID'] = 'container'
        self._point(SHA_A)
        refused = subprocess.run(
            ['bash', str(INFRA / 'deploy-pull.sh')], env=dict(env, DOCKER_ROLE_REFUSE='TEMPORARY on this database'),
            text=True, capture_output=True, check=False)
        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertFalse((root / 'ui-checked').exists())
        still = self._run_installed(root, dict(env, DOCKER_ROLE_REFUSE='TEMPORARY on this database'))
        self.assertEqual(still.returncode, 0, still.stderr)
        self.assertIn('checking again', still.stderr)
        self.assertIn('ui database role failed: obs_ui refused: TEMPORARY on this database', still.stderr)
        self.assertFalse((root / 'ui-checked').exists())
        mark = self._mark()
        fixed = self._run_installed(root, env)
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assertIn('ui started for %s' % SHA_A, fixed.stderr)
        docker = self._docker_since(mark)
        self.assertTrue(any(line.endswith('up -d --no-deps --force-recreate ui') for line in docker))
        self.assertFalse(any('hook' in line or 'stop ui' in line for line in docker))
        self.assertEqual((root / 'ui-checked').read_text().strip(), SHA_A)
        mark = self._mark()
        idle = self._run_installed(root, env)
        self.assertIn('already applied', idle.stderr)
        self.assertEqual(self._docker_since(mark), [])


class PolicyTests(unittest.TestCase):
    def test_instance_role_cannot_publish_a_release(self):
        policy = json.loads((INFRA / 'iam-policy.example.json').read_text())
        deploy = json.loads((INFRA / 'iam-deploy-policy.example.json').read_text())
        blob = json.dumps(policy) + json.dumps(deploy)
        self.assertIsNone(__import__('re').search(r'\d{12}', blob))
        puts = [s for s in policy['Statement'] if 's3:PutObject' in s['Action'] or s['Action'] == 's3:PutObject']
        self.assertEqual(len(puts), 1)
        self.assertTrue(puts[0]['Resource'].endswith('/backups/*'))
        self.assertNotIn('/current', puts[0]['Resource'])
        deploy_puts = [s for s in deploy['Statement'] if s['Action'] == 's3:PutObject']
        resources = ' '.join(deploy_puts[0]['Resource'])
        self.assertIn('/current', resources)
        self.assertIn('/releases/', resources)
        self.assertNotIn('/backups/', resources)

    def test_sources_do_not_publish_postgres_or_drop_volumes(self):
        compose = (INFRA / 'docker-compose.yml').read_text()
        self.assertNotIn('5432:5432', compose)
        self.assertIn('metabase/metabase:v0.65.10@sha256:3da2a28f292503bd9f94b9a10f02a903ff670aababdf620b18dcabb613cd0a5b', compose)
        self.assertIn('name: obs', compose)
        self.assertIn('pgdata:', compose)
        runner = (ROOT / 'ingest' / 'run_ingest.sh').read_text()
        self.assertNotIn('authorize-security-group', runner)
        self.assertNotIn('5432', runner)
        for name in ('deploy-pull.sh', 'deploy-core.sh', 'user-data.sh', 'backup-db.sh'):
            text = (INFRA / name).read_text()
            for line in text.splitlines():
                code = line.split('#', 1)[0]
                self.assertNotRegex(code, r'\bcompose\s+down\b')
                self.assertNotRegex(code, r'\bvolume\s+rm\b')
                # The puller lists these tokens only so compose() can refuse them.
                if 'down|' in code or '--volumes' in code and 'case' not in code and '|' in code:
                    continue
                self.assertNotIn('--volumes', code)
        ui = compose.split('\n  ui:\n', 1)[1].split('\n\n', 1)[0]
        self.assertNotIn('ports:', ui)
        self.assertIn('read_only: true', ui)
        self.assertIn('ALL', ui)
        self.assertIn('secrets.ui.env', ui)
        caddy = (INFRA / 'Caddyfile').read_text()
        self.assertIn('max_size 1MB', caddy)
        self.assertIn('reverse_proxy hook:8080', caddy)
        self.assertIn('path /hooks/github', caddy)
