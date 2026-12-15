"""Signature checks and the webhook handler. No Postgres."""
import hashlib
import hmac
import json
import threading
import unittest
import urllib.request
from unittest import mock

from ingest.hook import _Server, _handler_class, handle_delivery
from ingest.signature import verify_signature

SECRET = 'webhook-secret-placeholder'
REPO = 'OWNER/REPO'


def sign(raw, secret=SECRET):
    mac = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return 'sha256=' + mac


class Mem:
    def __init__(self):
        self.rows = []

    def insert_pending(self, delivery, event, repo):
        if any(row[0] == delivery for row in self.rows):
            return False
        self.rows.append((delivery, event, repo))
        return True


class Boom:
    def insert_pending(self, *args):
        raise AssertionError('signature failure must not record a row')


def deliver(raw, headers, store=None):
    return handle_delivery(raw, headers, SECRET, REPO, store if store is not None else Mem())


class SignatureTests(unittest.TestCase):
    def test_missing_and_wrong_are_rejected(self):
        raw = b'{"zen":"test"}'
        self.assertFalse(verify_signature(raw, None, SECRET))
        self.assertFalse(verify_signature(raw, '', SECRET))
        self.assertFalse(verify_signature(raw, 'sha256=' + ('ab' * 32), SECRET))
        self.assertFalse(verify_signature(raw, sign(raw, 'other-secret'), SECRET))

    def test_valid_uses_compare_digest(self):
        raw = b'{"zen":"test"}'
        header = sign(raw)
        with mock.patch('ingest.signature.hmac.compare_digest', return_value=True) as comp:
            self.assertTrue(verify_signature(raw, header, SECRET))
        comp.assert_called_once()

    def test_valid_round_trip(self):
        raw = b'{"a":1}'
        self.assertTrue(verify_signature(raw, sign(raw), SECRET))
        # Different bytes, even if they parse to the same JSON, do not match.
        self.assertFalse(verify_signature(b'{ "a": 1 }', sign(raw), SECRET))


class HandlerTests(unittest.TestCase):
    def test_missing_or_wrong_signature_is_401_and_writes_nothing(self):
        raw = b'not-json'
        for header in (None, '', 'sha256=' + ('00' * 32)):
            headers = {} if header is None else {'X-Hub-Signature-256': header}
            called = []

            def loads(_body, called=called):
                called.append(True)
                return {}

            status, body = handle_delivery(raw, headers, SECRET, REPO, Boom(), loads=loads)
            self.assertEqual(status, 401)
            self.assertEqual(body['error'], 'unauthorized')
            self.assertEqual(called, [])

    def test_valid_signature_of_bad_json_is_400_after_verify(self):
        raw = b'not-json'
        status, body = deliver(raw, {
            'X-Hub-Signature-256': sign(raw),
            'X-GitHub-Event': 'issues',
            'X-GitHub-Delivery': 'delivery-1',
        }, Mem())
        self.assertEqual(status, 400)
        self.assertEqual(body['error'], 'invalid json')

    def test_accepts_issue_event_once(self):
        raw = json.dumps({'repository': {'full_name': REPO}, 'action': 'opened'}).encode()
        headers = {
            'X-Hub-Signature-256': sign(raw),
            'X-GitHub-Event': 'issues',
            'X-GitHub-Delivery': 'delivery-1',
        }
        store = Mem()
        status, body = handle_delivery(raw, headers, SECRET, REPO, store)
        self.assertEqual(status, 202)
        self.assertTrue(body['ok'])
        self.assertEqual(store.rows, [('delivery-1', 'issues', REPO)])
        status, body = handle_delivery(raw, headers, SECRET, REPO, store)
        self.assertEqual(status, 202)
        self.assertTrue(body['duplicate'])
        self.assertEqual(len(store.rows), 1)

    def test_wrong_event_wrong_repo_and_ping_do_not_record(self):
        store = Mem()
        cases = [
            ('push', REPO, 'delivery-push'),
            ('issues', 'OTHER/REPO', 'delivery-repo'),
            ('ping', REPO, 'delivery-ping'),
        ]
        for event, repo, delivery in cases:
            raw = json.dumps({'repository': {'full_name': repo}}).encode()
            status, body = handle_delivery(raw, {
                'X-Hub-Signature-256': sign(raw),
                'X-GitHub-Event': event,
                'X-GitHub-Delivery': delivery,
            }, SECRET, REPO, store)
            self.assertEqual(status, 202, event)
            self.assertNotIn('error', body)
        self.assertEqual(store.rows, [])

    def test_pull_request_label_and_comment_are_accepted(self):
        store = Mem()
        for event in ('pull_request', 'label', 'issue_comment'):
            raw = json.dumps({'repository': {'full_name': REPO}}).encode()
            status, _body = handle_delivery(raw, {
                'X-Hub-Signature-256': sign(raw),
                'X-GitHub-Event': event,
                'X-GitHub-Delivery': 'delivery-' + event,
            }, SECRET, REPO, store)
            self.assertEqual(status, 202)
        self.assertEqual(len(store.rows), 3)


class HttpTests(unittest.TestCase):
    def test_http_missing_signature_401(self):
        store = Mem()
        server = _Server(('127.0.0.1', 0), _handler_class(SECRET, REPO, store))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            req = urllib.request.Request(
                'http://127.0.0.1:%d/hooks/github' % port,
                data=b'{"repository":{"full_name":"OWNER/REPO"}}',
                method='POST',
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(caught.exception.code, 401)
            self.assertEqual(store.rows, [])
        finally:
            server.shutdown()
            server.server_close()
