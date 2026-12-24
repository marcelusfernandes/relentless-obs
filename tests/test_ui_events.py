"""Board UI: server-sent events after an ingest run (contract section 4, `api/events`)."""
import json
import unittest

from ingest import board_signal
from ui.app import BoardWatcher, StoreUnavailable
from ui_fakes import REPO, Clock, make_app, sign_in


def parse_event(chunk):
    lines = chunk.decode('utf-8').strip().split('\n')
    assert lines[0] == 'event: board', lines
    return json.loads(lines[1][len('data: '):])['version']


def ingest_run(store, labels_of_142):
    """What ingest.py does at the end of a run: upsert rows, then signal_if_changed in the same transaction."""
    store.issues[0]['labels'] = labels_of_142
    rows = [(REPO, r['issue_number'], r['labels']) for r in store.issues]
    return board_signal.signal_if_changed(store.cursor(), REPO, board_signal.fingerprint(rows, [], []))


class EventTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.app, self.store, self.http = make_app(clock=self.clock, keepalive_seconds=0.01)
        self.cookies, _csrf = sign_in(self.app)
        self.watcher = BoardWatcher(self.app, self.store)
        self.watcher.check_once()

    def open_stream(self):
        response = self.app.handle('GET', '/api/events', self.cookies)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header('Content-Type'), 'text/event-stream; charset=utf-8')
        self.assertEqual(next(response.stream), b'retry: 5000\n\n')
        return response.stream

    def board_version(self):
        return self.app.handle('GET', '/api/board', self.cookies).json()['version']

    def test_event_right_after_connect(self):
        stream = self.open_stream()
        self.assertEqual(parse_event(next(stream)), self.board_version())
        stream.close()

    def test_event_after_ingest_that_changed_data(self):
        stream = self.open_stream()
        first = parse_event(next(stream))
        self.assertTrue(ingest_run(self.store, 'state:done'))
        self.assertEqual(len(self.store.notifications), 1)
        self.assertEqual(self.store.notifications[0][0], 'obs_board')
        self.assertTrue(self.watcher.check_once())
        version = parse_event(next(stream))
        self.assertNotEqual(version, first)
        self.assertEqual(version, self.board_version())
        stream.close()

    def test_signal_is_handled_again_when_reading_the_board_failed(self):
        """24/12 review: the signal counts as handled only once its version is published."""
        stream = self.open_stream()
        first = parse_event(next(stream))
        self.assertTrue(ingest_run(self.store, 'state:done'))
        real = self.app.current_version

        def down():
            raise StoreUnavailable()
        self.app.current_version = down
        with self.assertRaises(StoreUnavailable):
            self.watcher.check_once()
        self.app.current_version = real
        self.assertTrue(self.watcher.check_once())
        version = parse_event(next(stream))
        self.assertNotEqual(version, first)
        self.assertEqual(version, self.board_version())
        self.assertFalse(self.watcher.check_once())
        stream.close()

    def test_no_event_after_ingest_without_change(self):
        ingest_run(self.store, 'state:done')
        self.watcher.check_once()
        stream = self.open_stream()
        next(stream)
        self.assertFalse(ingest_run(self.store, 'state:done'))
        self.assertEqual(len(self.store.notifications), 1)
        self.assertFalse(self.watcher.check_once())
        self.assertEqual(next(stream), b': keep-alive\n\n')
        stream.close()

    def test_keep_alive_when_idle(self):
        stream = self.open_stream()
        next(stream)
        self.assertEqual(next(stream), b': keep-alive\n\n')
        self.assertEqual(next(stream), b': keep-alive\n\n')
        stream.close()

    def test_stream_ends_when_session_expires(self):
        stream = self.open_stream()
        next(stream)
        self.clock.now += 8 * 3600
        with self.assertRaises(StopIteration):
            next(stream)

    def test_stream_cap_and_release(self):
        streams = [self.open_stream() for _ in range(3)]  # max_streams=3 in make_app
        response = self.app.handle('GET', '/api/events', self.cookies)
        self.assertEqual(response.status, 503)
        streams[0].close()
        self.open_stream().close()
        for stream in streams[1:]:
            stream.close()

    def test_database_down_on_connect_is_503_and_releases_slot(self):
        self.store.down = True
        for _ in range(5):
            self.assertEqual(self.app.handle('GET', '/api/events', self.cookies).status, 503)
        self.store.down = False
        self.open_stream().close()


class SignalTests(unittest.TestCase):
    def test_fingerprint_ignores_row_order_and_sees_changes(self):
        a = [('R', 1, 'state:todo'), ('R', 2, 'state:review')]
        self.assertEqual(board_signal.fingerprint(a, [], []), board_signal.fingerprint(list(reversed(a)), [], []))
        b = [('R', 1, 'state:todo'), ('R', 2, 'state:done')]
        self.assertNotEqual(board_signal.fingerprint(a, [], []), board_signal.fingerprint(b, [], []))
        self.assertNotEqual(board_signal.fingerprint(a, [], []), board_signal.fingerprint(a, [], [('R', 3, 'M')]))

    def test_signal_only_when_changed(self):
        _app, store, _http = make_app()
        cur = store.cursor()
        self.assertTrue(board_signal.signal_if_changed(cur, REPO, 'f' * 64))
        self.assertFalse(board_signal.signal_if_changed(cur, REPO, 'f' * 64))
        self.assertTrue(board_signal.signal_if_changed(cur, REPO, 'e' * 64))
        self.assertEqual(store.notifications, [('obs_board', 'f' * 16), ('obs_board', 'e' * 16)])


if __name__ == '__main__':
    unittest.main()
