"""Board UI: issue panel and comments (contract section 5). GitHub is a recorded fake."""
import json
import unittest

from ui import github as ghmod
from ui_fakes import READ_TOKEN, issue_json, make_app, sign_in, timeline_json, user_token, write_headers


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, self.http = make_app()
        self.cookies, _csrf = sign_in(self.app)

    def get(self, number=142):
        return self.app.handle('GET', '/api/issues/%s' % number, self.cookies)

    def test_panel_shape_and_timeline(self):
        response = self.get()
        self.assertEqual(response.status, 200)
        body = response.json()
        self.assertEqual((body['column'], body['anomaly']), ('review', None))
        self.assertEqual(body['labels'], ['state:review', 'review:approved'])
        self.assertEqual(body['milestone'], 3)
        self.assertEqual(body['pr']['number'], 151)
        self.assertEqual(body['author'], {'login': 'octocat', 'avatarUrl': 'https://avatars.githubusercontent.com/u/1', 'isBot': False})
        self.assertEqual(body['body'], 'Body <b>source</b>')
        self.assertFalse(body['timelineTruncated'])
        kinds = [item['kind'] for item in body['timeline']]
        self.assertEqual(kinds, ['labeled', 'milestoned', 'commented', 'unlabeled', 'closed'])  # cross-referenced left out
        labeled, milestoned, commented, unlabeled, closed = body['timeline']
        self.assertEqual(labeled, {'id': 'event-1', 'kind': 'labeled', 'createdAt': '2026-12-23T21:40:02Z', 'label': 'state:review',
                                   'actor': {'login': 'relentless-cloud[bot]', 'avatarUrl': 'https://avatars.githubusercontent.com/u/2', 'isBot': True}})
        self.assertEqual(milestoned['milestoneTitle'], 'Phase 1')
        self.assertEqual(commented['id'], 'comment-2231')
        self.assertEqual(commented['body'], 'Looks good')
        self.assertTrue(commented['url'].endswith('#issuecomment-2231'))
        self.assertEqual(unlabeled['label'], 'state:in-progress')
        self.assertNotIn('label', closed)
        stamps = [item['createdAt'] for item in body['timeline']]
        self.assertEqual(stamps, sorted(stamps))

    def test_closed_issue_panel_is_done_whatever_its_labels(self):
        cases = {
            'in-progress': [{'name': 'state:in-progress'}],
            'no state': [{'name': 'type:fix'}],
            'two states': [{'name': 'state:todo'}, {'name': 'state:review'}],
        }
        for name, labels in cases.items():
            with self.subTest(case=name):
                self.http.overrides[('GET', r'/repos/OWNER/REPO/issues/142$')] = (
                    200, {}, json.dumps(issue_json(state='closed', labels=labels)).encode())
                body = self.get().json()
                self.assertEqual((body['state'], body['column'], body['anomaly']), ('closed', 'done', None))
        self.http.overrides[('GET', r'/repos/OWNER/REPO/issues/142$')] = (
            200, {}, json.dumps(issue_json(labels=[{'name': 'state:done'}])).encode())
        body = self.get().json()
        self.assertEqual((body['state'], body['column'], body['anomaly']), ('open', 'done', None))

    def test_reads_use_the_read_only_token(self):
        self.get()
        reads = [c for c in self.http.calls if '/repos/OWNER/REPO/' in c['url']]
        self.assertTrue(reads)
        for call in reads:
            self.assertEqual(call['method'], 'GET')
            self.assertEqual(call['headers']['Authorization'], 'Bearer ' + READ_TOKEN)
        # The only call with the person's token is the access check on the repo itself.
        checks = [c for c in self.http.calls if c['url'].endswith('/repos/OWNER/REPO')]
        self.assertTrue(checks)
        for call in checks:
            self.assertEqual(call['method'], 'GET')
            self.assertNotEqual(call['headers']['Authorization'], 'Bearer ' + READ_TOKEN)

    def test_truncated_timeline(self):
        self.http.timeline_pages = [timeline_json()] * 3
        original = ghmod.TIMELINE_MAX_PAGES
        ghmod.TIMELINE_MAX_PAGES = 2
        try:
            body = self.get().json()
        finally:
            ghmod.TIMELINE_MAX_PAGES = original
        self.assertTrue(body['timelineTruncated'])
        self.assertEqual(len(self.http.calls_to('GET', '/timeline')), 2)

    def test_missing_issue_and_pull_request_are_404(self):
        for number in (404, 9, 0, 'abc', '99999999999'):
            with self.subTest(number=number):
                response = self.get(number)
                self.assertEqual(response.status, 404)
                self.assertEqual(response.json()['error'], 'not_found')

    def test_github_failure_is_502(self):
        self.http.overrides[('GET', r'/issues/142$')] = (500, {}, b'{}')
        response = self.get()
        self.assertEqual(response.status, 502)
        self.assertEqual(response.json()['error'], 'github_unavailable')


class CommentTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, self.http = make_app()
        self.cookies, self.csrf = sign_in(self.app)

    def post(self, payload, number=142, raw=None):
        body = raw if raw is not None else json.dumps(payload).encode()
        return self.app.handle('POST', '/api/issues/%s/comments' % number, write_headers(self.cookies, self.csrf), body)

    def test_comment_is_created_with_the_users_token_and_no_label(self):
        response = self.post({'body': 'Approved, merge it'})
        self.assertEqual(response.status, 201)
        item = response.json()['item']
        self.assertEqual(item['kind'], 'commented')
        self.assertEqual(item['body'], 'Approved, merge it')
        self.assertEqual(item['actor']['login'], 'alice')
        self.assertFalse(item['actor']['isBot'])
        self.assertTrue(item['id'].startswith('comment-'))
        posts = self.http.calls_to('POST', '/repos/')
        self.assertEqual(len(posts), 1)
        self.assertTrue(posts[0]['url'].endswith('/repos/OWNER/REPO/issues/142/comments'))
        self.assertEqual(posts[0]['headers']['Authorization'], 'Bearer ' + user_token('alice'))
        self.assertEqual(json.loads(posts[0]['body']), {'body': 'Approved, merge it'})
        writes = [c for c in self.http.calls if c['method'] in ('POST', 'PATCH', 'PUT', 'DELETE') and 'api.github.com' in c['url']]
        self.assertEqual(writes, posts)  # no label call, no other write
        self.assertFalse([c for c in self.http.calls if '/labels' in c['url']])

    def test_body_limits(self):
        self.assertEqual(self.post({'body': 'x' * 65536}).status, 201)
        for payload in ({'body': ''}, {'body': '   \n'}, {'body': 'x' * 65537}, {'body': 5}, {}, ['body'], {'text': 'hi'}):
            with self.subTest(payload=str(payload)[:40]):
                response = self.post(payload)
                self.assertEqual(response.status, 422)
                self.assertEqual(response.json()['error'], 'invalid')
        self.assertEqual(self.post(None, raw=b'not json').status, 422)
        self.assertEqual(self.post(None, raw=b'\xff\xfe').status, 422)

    def test_comment_on_pull_request_or_missing_issue_is_404(self):
        self.assertEqual(self.post({'body': 'hi'}, number=9).status, 404)
        self.assertEqual(self.post({'body': 'hi'}, number=404).status, 404)
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])

    def test_expired_github_token_drops_the_session(self):
        self.http.overrides[('POST', r'/comments$')] = (401, {}, b'{}')
        response = self.post({'body': 'hi'})
        self.assertEqual(response.status, 401)
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 401)

    def test_read_token_refused_before_commenting_is_502_and_keeps_the_session(self):
        """24/12 review: the service's read token failing says nothing about the person's sign-in."""
        for status in (401, 403, 500):
            with self.subTest(status=status):
                self.http.overrides[('GET', r'/issues/142$')] = (status, {}, b'{}')
                response = self.post({'body': 'hi'})
                self.assertEqual(response.status, 502)
                self.assertEqual(response.json()['error'], 'github_unavailable')
                self.assertEqual(response.json()['message'], 'GitHub did not answer. Try again.')
                self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)
        self.assertEqual(self.http.calls_to('POST', '/comments'), [])
        read = self.http.calls_to('GET', '/issues/142')[-1]
        self.assertEqual(read['headers']['Authorization'], 'Bearer ' + READ_TOKEN)

    def test_github_refusal_is_502(self):
        self.http.overrides[('POST', r'/comments$')] = (403, {}, b'{}')
        response = self.post({'body': 'hi'})
        self.assertEqual(response.status, 502)
        self.assertEqual(response.json()['error'], 'github_unavailable')
        self.assertEqual(self.app.handle('GET', '/api/me', self.cookies).status, 200)


if __name__ == '__main__':
    unittest.main()
