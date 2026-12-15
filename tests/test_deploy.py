"""Release puller: sha256 refusal, hook/worker-only restart, rollback keeps the previous tree."""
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
        self.aws_log = self.tmp / 'aws.log'
        self._fake_aws()
        self._fake_docker()
        stage = self.tmp / 'stage'
        target = stage / 'ingest' / 'infra'
        target.mkdir(parents=True)
        for name in (
            'Caddyfile', 'docker-compose.yml', 'Dockerfile', 'init-metabase-db.sql',
            'deploy-pull.sh', 'render-env.sh', 'backup-db.sh', 'row-counts.sh', 'row-counts.sql',
            'obs-deploy.service', 'obs-deploy.timer', 'obs-backup.service', 'obs-backup.timer',
        ):
            shutil.copy(INFRA / name, target / name)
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
              exit 0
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

    def test_release_restarts_only_hook_and_worker_and_rolls_back(self):
        root = self.tmp / 'root-ok'
        self._config(root)
        (root / '.bootstrapped').write_text('ok\n')
        self._point(SHA_A)
        first = self._run(root)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        docker = self.docker_log.read_text()
        self.assertIn('up -d --no-deps --force-recreate hook worker', docker)
        self.assertNotIn(' down', ' ' + docker)
        self.assertNotIn('--volumes', docker)
        secret = (root / 'secrets.env').read_text()
        self.assertIn('GH_TOKEN=readonly-token-placeholder', secret)
        self.assertIn('GITHUB_WEBHOOK_SECRET=webhook-secret-placeholder', secret)
        self.assertNotIn('readonly-token-placeholder', first.stdout + first.stderr)
        self.assertEqual(stat.S_IMODE((root / 'secrets.env').stat().st_mode), 0o600)
        lines_after_first = len(self.docker_log.read_text().splitlines())
        again = self._run(root)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('already at', again.stderr)
        self.assertEqual(len(self.docker_log.read_text().splitlines()), lines_after_first)
        self._point(SHA_B)
        second = self._run(root)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_B)
        self.assertTrue((root / 'releases' / SHA_A).is_dir())
        self._point(SHA_A)
        rolled = self._run(root)
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(os.readlink(root / 'current'), 'releases/' + SHA_A)
        self.assertTrue((root / 'releases' / SHA_B).is_dir())

    def test_bootstrap_does_not_delete_volumes(self):
        root = self.tmp / 'root-boot'
        self._config(root)
        self._point(SHA_A)
        self.docker_log.write_text('')
        result = self._run(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        docker = self.docker_log.read_text()
        self.assertIn('up -d\n', docker + '\n')
        self.assertNotIn(' down', ' ' + docker)
        self.assertNotIn('--volumes', docker)
        self.assertTrue((root / '.bootstrapped').is_file())
        self.assertIn('skip pre-bootstrap dump', result.stderr)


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
        self.assertIn('name: obs', compose)
        self.assertIn('pgdata:', compose)
        runner = (ROOT / 'ingest' / 'run_ingest.sh').read_text()
        self.assertNotIn('authorize-security-group', runner)
        self.assertNotIn('5432', runner)
        for name in ('deploy-pull.sh', 'user-data.sh', 'backup-db.sh'):
            text = (INFRA / name).read_text()
            for line in text.splitlines():
                code = line.split('#', 1)[0]
                self.assertNotRegex(code, r'\bcompose\s+down\b')
                self.assertNotRegex(code, r'\bvolume\s+rm\b')
                # The puller lists these tokens only so compose() can refuse them.
                if 'down|' in code or '--volumes' in code and 'case' not in code and '|' in code:
                    continue
                self.assertNotIn('--volumes', code)
        caddy = (INFRA / 'Caddyfile').read_text()
        self.assertIn('max_size 1MB', caddy)
        self.assertIn('reverse_proxy hook:8080', caddy)
        self.assertIn('path /hooks/github', caddy)
