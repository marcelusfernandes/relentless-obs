"""Worker pipeline: a failing step's stderr reaches ingest_runs.error; the pinned gh is checksummed."""
import pathlib
import re
import subprocess
import sys
import unittest

from ingest import worker

ROOT = pathlib.Path(__file__).resolve().parents[1]
INFRA = ROOT / 'ingest' / 'infra'


class WorkerStepTests(unittest.TestCase):
    def test_failed_step_error_carries_stderr_tail(self):
        cmd = [sys.executable, '-c', 'import sys; sys.stderr.write("boom: Unknown JSON field\\n"); sys.exit(1)']
        with self.assertRaises(subprocess.CalledProcessError) as ctx:
            worker.run_step(cmd, None, 30)
        text = worker.error_text(ctx.exception)
        self.assertIn('CalledProcessError', text)
        self.assertIn('Unknown JSON field', text)
        self.assertLessEqual(len(text), 2000)

    def test_ok_step_does_not_raise(self):
        worker.run_step([sys.executable, '-c', 'pass'], None, 30)

    def test_error_text_keeps_only_the_tail(self):
        exc = subprocess.CalledProcessError(1, ['x'], stderr='a' * 5000 + 'END')
        text = worker.error_text(exc)
        self.assertTrue(text.endswith('END'))
        self.assertLessEqual(len(text), 2000)


class GhPinTests(unittest.TestCase):
    def test_pinned_gh_has_checksums_for_both_arches(self):
        version = re.search(r'^ARG GH_VERSION=(\S+)$', (INFRA / 'Dockerfile').read_text(), re.M).group(1)
        sums = (INFRA / 'gh-checksums.sha256').read_text()
        for arch in ('amd64', 'arm64'):
            self.assertRegex(sums, r'(?m)^[0-9a-f]{64}  gh_%s_linux_%s\.tar\.gz$' % (re.escape(version), arch))

    def test_pinned_gh_supports_closing_issue_references(self):
        # ingest.py asks gh pr list for closingIssuesReferences; gh 2.62.0 rejects that field.
        version = re.search(r'^ARG GH_VERSION=(\S+)$', (INFRA / 'Dockerfile').read_text(), re.M).group(1)
        self.assertGreaterEqual(tuple(int(x) for x in version.split('.')), (2, 103, 0))


if __name__ == '__main__':
    unittest.main()
