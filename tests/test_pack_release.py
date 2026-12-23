"""pack-release.sh: the built board front rides inside the release, byte for byte reproducible."""
import os
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ingest' / 'infra' / 'pack-release.sh'


def _git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
               GIT_AUTHOR_DATE='2026-01-01T00:00:00Z', GIT_COMMITTER_DATE='2026-01-01T00:00:00Z')
    return subprocess.run(['git', '-c', 'init.defaultBranch=main', *args], cwd=repo, env=env,
                          check=True, capture_output=True, text=True).stdout


class PackReleaseTests(unittest.TestCase):
    def setUp(self):
        self.repo = pathlib.Path(tempfile.mkdtemp(prefix='obs-pack-'))
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        _git(self.repo, 'init', '-q')
        (self.repo / 'README.md').write_text('x\n')

    def _commit(self):
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-q', '-m', 'c')

    def _pack(self, out='dist'):
        return subprocess.run(['bash', str(SCRIPT), out], cwd=self.repo, text=True,
                              capture_output=True, check=False)

    def _with_front(self):
        web = self.repo / 'ui' / 'web'
        web.mkdir(parents=True)
        (web / 'package.json').write_text('{"name":"web"}\n')
        (web / '.gitignore').write_text('dist/\n')
        self._commit()
        return web

    def _build(self, web):
        (web / 'dist' / 'assets').mkdir(parents=True)
        (web / 'dist' / 'index.html').write_text('<!doctype html><title>board</title>\n')
        (web / 'dist' / 'assets' / 'index-abc.js').write_text('console.log(1)\n')

    def test_without_front_keeps_the_plain_archive(self):
        self._commit()
        result = self._pack()
        self.assertEqual(result.returncode, 0, result.stderr)
        tars = list((self.repo / 'dist').glob('obs-*.tar.gz'))
        self.assertEqual(len(tars), 1)
        with tarfile.open(tars[0]) as archive:
            self.assertIn('README.md', archive.getnames())

    def test_tracked_front_without_build_fails(self):
        self._with_front()
        result = self._pack()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ui/web/dist/index.html is missing', result.stderr)
        self.assertEqual(list((self.repo / 'dist').glob('*.tar.gz')) if (self.repo / 'dist').exists() else [], [])

    def test_build_is_appended_and_reproducible(self):
        web = self._with_front()
        self._build(web)
        first = self._pack('out1')
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self._pack('out2')
        self.assertEqual(second.returncode, 0, second.stderr)
        one = next((self.repo / 'out1').glob('obs-*.tar.gz'))
        two = next((self.repo / 'out2').glob('obs-*.tar.gz'))
        self.assertEqual(one.read_bytes(), two.read_bytes())
        with tarfile.open(one) as archive:
            names = archive.getnames()
            self.assertIn('ui/web/dist/index.html', names)
            self.assertIn('ui/web/dist/assets/index-abc.js', names)
            self.assertIn('ui/web/package.json', names)
            for member in archive.getmembers():
                self.assertFalse(member.name.startswith(('/', '../')), member.name)
                self.assertFalse(member.issym() or member.islnk(), member.name)
                if member.name.startswith('ui/web/dist'):
                    self.assertEqual((member.uid, member.gid), (0, 0))
                    self.assertFalse(member.mode & 0o022, member.name)
        pointer = (self.repo / 'out1' / 'current').read_text()
        self.assertIn(_git(self.repo, 'rev-parse', 'HEAD').strip(), pointer)

    def test_symlink_in_build_is_refused(self):
        web = self._with_front()
        self._build(web)
        os.symlink('/etc/passwd', web / 'dist' / 'leak')
        result = self._pack()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('only files and directories', result.stderr)


if __name__ == '__main__':
    unittest.main()
