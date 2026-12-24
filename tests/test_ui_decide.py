import json
import unittest
from ui_fakes import make_app, sign_in, user_token, write_headers

PENDING = ['state:blocked', 'human:pending', 'type:fix']
LABELS = '/issues/142/labels'


def tags(names):
    return [{'name': name} for name in names]


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.app, _, self.http = make_app()
        cookies, csrf = sign_in(self.app)
        self.headers = write_headers(cookies, csrf)
        self.http.issues[142]['labels'] = tags(PENDING)
        self.http.overrides['POST', LABELS + '$'] = (200, {}, json.dumps(tags(PENDING + ['human:decided'])).encode())
        self.http.overrides['DELETE', LABELS + '/human%3Apending$'] = (
            200, {}, json.dumps(tags(['state:blocked', 'type:fix', 'human:decided'])).encode())
        self.http.calls.clear()

    def send(self, number=142):
        return self.app.handle('POST', '/api/issues/%d/decide' % number, self.headers, b'{}')

    def writes(self):
        return [x for x in self.http.calls if x['method'] != 'GET']

    def test_one_click_changes_only_the_human_labels_as_the_human(self):
        self.assertEqual(self.send().json(), {'number': 142, 'decided': True})
        add, remove = self.writes()
        self.assertEqual(json.loads(add['body']), {'labels': ['human:decided']})
        self.assertEqual(remove['method'], 'DELETE')
        self.assertTrue(remove['url'].endswith('/labels/human%3Apending'))
        for call in self.writes():
            self.assertEqual(call['headers']['Authorization'], 'Bearer ' + user_token('alice'))

    def test_recheck_and_csrf(self):
        for state, labels in [('closed', PENDING), ('open', PENDING + ['human:decided']),
                              ('open', PENDING + ['state:review']), ('open', ['human:pending']),
                              ('open', ['state:blocked'])]:
            self.http.issues[142].update(state=state, labels=tags(labels))
            self.assertEqual(self.send().status, 409)
        self.assertEqual(self.send(9).status, 404)
        self.assertEqual(self.app.handle('POST', '/api/issues/142/decide').status, 401)
        self.headers.pop('X-CSRF-Token')
        self.assertEqual(self.send().status, 403)
        self.assertFalse(self.writes())

    def test_refused_add_keeps_pending(self):
        self.http.overrides['POST', LABELS + '$'] = (403, {}, b'{}')
        self.assertEqual(self.send().status, 502)
        self.assertEqual(len(self.writes()), 1)

    def test_never_report_success_when_cleanup_fails(self):
        self.http.overrides['DELETE', LABELS + '/human%3Apending$'] = (500, {}, b'{}')
        self.assertEqual(self.send().status, 502)
        self.assertEqual(len(self.writes()), 2)
