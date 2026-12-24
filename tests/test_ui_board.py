"""Board UI: column derivation, board payload, version and ETag (contract section 4)."""
import datetime
import unittest

from ui import board
from ui_fakes import REPO, make_app, sign_in, utc


class ColumnTests(unittest.TestCase):
    def test_exactly_one_state_label_gives_its_column(self):
        for column in board.COLUMNS:
            with self.subTest(column=column):
                self.assertEqual(board.derive_column(['type:fix', 'state:' + column]), (column, None))

    def test_zero_state_labels_is_none_missing_state(self):
        self.assertEqual(board.derive_column([]), ('none', 'missing-state'))
        self.assertEqual(board.derive_column(['type:fix', 'review:approved']), ('none', 'missing-state'))

    def test_two_state_labels_is_none_multiple_states(self):
        self.assertEqual(board.derive_column(['state:todo', 'state:review']), ('none', 'multiple-states'))
        self.assertEqual(board.derive_column(['state:todo', 'state:review', 'state:done']), ('none', 'multiple-states'))

    def test_unknown_state_value_does_not_count(self):
        self.assertEqual(board.derive_column(['state:parked']), ('none', 'missing-state'))
        self.assertEqual(board.derive_column(['state:parked', 'state:done']), ('done', None))


class ExactLabelTests(unittest.TestCase):
    """QA A5: one label named `area,state:review` is one label, not `area` plus `state:review`."""

    def row(self, **extra):
        data = {'issue_number': 5, 'title': 't', 'state': 'open', 'labels': 'area,state:review', 'milestone_number': None,
                'created_at': None, 'updated_at': None, 'closed_at': None}
        data.update(extra)
        return data

    def test_labels_json_keeps_a_comma_label_whole(self):
        for exact in (['area,state:review'], '["area,state:review"]'):
            with self.subTest(exact=exact):
                row = self.row(labels_json=exact)
                self.assertEqual(board.row_labels(row), ['area,state:review'])
                card = board.issue_card(REPO, row, None)
                self.assertEqual((card['column'], card['anomaly']), ('none', 'missing-state'))
                self.assertEqual(card['labels'], ['area,state:review'])

    def test_rows_without_labels_json_fall_back_to_the_old_column(self):
        for exact in (None, 'not json', '{"a":1}', 7):
            with self.subTest(exact=exact):
                self.assertEqual(board.row_labels(self.row(labels_json=exact)), ['area', 'state:review'])
        self.assertEqual(board.row_labels(self.row()), ['area', 'state:review'])
        self.assertEqual(board.row_labels(self.row(labels=None)), [])

    def test_empty_labels_json_means_no_labels(self):
        self.assertEqual(board.row_labels(self.row(labels_json=[])), [])

    def test_board_and_panel_agree(self):
        app, store, http = make_app()
        store.issues[0]['labels'] = 'area,state:review'
        store.issues[0]['labels_json'] = ['area,state:review']
        http.issues[142]['labels'] = [{'name': 'area,state:review'}]
        cookies, _csrf = sign_in(app)
        card = [c for c in app.handle('GET', '/api/board', cookies).json()['issues'] if c['number'] == 142][0]
        panel = app.handle('GET', '/api/issues/142', cookies).json()
        self.assertEqual((card['column'], card['anomaly']), ('none', 'missing-state'))
        self.assertEqual((panel['column'], panel['anomaly']), (card['column'], card['anomaly']))


class ClosedIssueColumnTests(unittest.TestCase):
    """Contract section 4: a closed issue is always done, with no anomaly."""

    def test_closed_with_in_progress_label_is_done(self):
        self.assertEqual(board.derive_column(['state:in-progress', 'type:fix'], 'closed'), ('done', None))

    def test_closed_without_state_label_is_done(self):
        self.assertEqual(board.derive_column([], 'closed'), ('done', None))
        self.assertEqual(board.derive_column(['epic'], 'closed'), ('done', None))

    def test_closed_with_two_state_labels_is_done(self):
        self.assertEqual(board.derive_column(['state:todo', 'state:review'], 'closed'), ('done', None))

    def test_open_with_done_label_stays_done(self):
        self.assertEqual(board.derive_column(['state:done'], 'open'), ('done', None))
        self.assertEqual(board.derive_column(['state:done']), ('done', None))

    def test_open_rule_is_unchanged(self):
        self.assertEqual(board.derive_column(['state:in-progress'], 'open'), ('in-progress', None))
        self.assertEqual(board.derive_column([], 'open'), ('none', 'missing-state'))
        self.assertEqual(board.derive_column(['state:todo', 'state:review'], 'open'), ('none', 'multiple-states'))

    def test_board_cards_follow_the_closed_rule(self):
        app, store, _http = make_app()
        cookies, _csrf = sign_in(app)
        closed_at = utc(2026, 12, 23, 20)
        store.issues = [
            {'issue_number': 1, 'title': 'closed in progress', 'state': 'closed', 'labels': 'state:in-progress',
             'milestone_number': None, 'created_at': utc(2026, 12, 1), 'updated_at': closed_at, 'closed_at': closed_at},
            {'issue_number': 2, 'title': 'closed no state', 'state': 'closed', 'labels': 'type:fix',
             'milestone_number': None, 'created_at': utc(2026, 12, 1), 'updated_at': closed_at, 'closed_at': closed_at},
            {'issue_number': 3, 'title': 'closed two states', 'state': 'closed', 'labels': 'state:todo,state:review',
             'milestone_number': None, 'created_at': utc(2026, 12, 1), 'updated_at': closed_at, 'closed_at': closed_at},
            {'issue_number': 4, 'title': 'open done', 'state': 'open', 'labels': 'state:done',
             'milestone_number': None, 'created_at': utc(2026, 12, 1), 'updated_at': closed_at, 'closed_at': None},
            {'issue_number': 5, 'title': 'open in progress', 'state': 'open', 'labels': 'state:in-progress',
             'milestone_number': None, 'created_at': utc(2026, 12, 1), 'updated_at': closed_at, 'closed_at': None},
        ]
        cards = {c['number']: c for c in app.handle('GET', '/api/board', cookies).json()['issues']}
        got = {n: (c['state'], c['column'], c['anomaly']) for n, c in cards.items()}
        self.assertEqual(got, {
            1: ('closed', 'done', None), 2: ('closed', 'done', None), 3: ('closed', 'done', None),
            4: ('open', 'done', None), 5: ('open', 'in-progress', None)})
        self.assertEqual(cards[1]['labels'], ['state:in-progress'])  # labels still shown as they are


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, self.http = make_app()
        self.cookies, _csrf = sign_in(self.app)

    def get(self, headers=None):
        return self.app.handle('GET', '/api/board', dict(self.cookies, **(headers or {})))

    def test_board_shape(self):
        response = self.get()
        self.assertEqual(response.status, 200)
        body = response.json()
        self.assertEqual(list(body), ['repo', 'version', 'generatedAt', 'lastIngestAt', 'doneWindowDays', 'milestones', 'issues'])
        self.assertEqual(body['repo'], REPO)
        self.assertEqual(body['lastIngestAt'], '2026-12-23T22:09:41Z')
        self.assertEqual(body['doneWindowDays'], 30)
        self.assertEqual(body['milestones'][0], {
            'number': 3, 'title': 'Phase 1', 'description': 'Exit criterion', 'state': 'open', 'dueOn': None,
            'openIssues': 4, 'closedIssues': 9, 'url': 'https://github.com/OWNER/REPO/milestone/3'})
        epic, card = body['issues']
        self.assertEqual(card, {
            'number': 142, 'title': 'Reject an expired lease', 'url': 'https://github.com/OWNER/REPO/issues/142',
            'state': 'open', 'column': 'review', 'anomaly': None,
            'labels': ['state:review', 'review:approved', 'merge:human', 'type:fix'], 'isEpic': False, 'milestone': 3,
            'pr': {'number': 151, 'state': 'open', 'ci': 'success', 'url': 'https://github.com/OWNER/REPO/pull/151'},
            'createdAt': '2026-12-20T14:02:11Z', 'updatedAt': '2026-12-23T21:58:30Z'})
        self.assertTrue(epic['isEpic'])
        self.assertEqual((epic['column'], epic['anomaly']), ('none', 'missing-state'))
        self.assertIsNone(epic['pr'])
        self.assertIsNone(epic['milestone'])
        self.assertEqual(response.header('ETag'), '"%s"' % body['version'])

    def test_updated_at_stays_null_for_a_row_never_synced(self):
        """Contract: updatedAt may be null (row from before the first sync); no date is made up."""
        self.store.issues.append({'issue_number': 3, 'title': 'Old closed', 'state': 'closed', 'labels': 'state:done',
                                  'milestone_number': None, 'created_at': None, 'updated_at': None,
                                  'closed_at': None})
        self.store.issues[0]['updated_at'] = None
        response = self.get()
        self.assertEqual(response.status, 200)
        cards = {c['number']: c for c in response.json()['issues']}
        self.assertIsNone(cards[3]['updatedAt'])
        self.assertIsNone(cards[3]['createdAt'])
        self.assertEqual(cards[3]['column'], 'done')
        self.assertIsNone(cards[142]['updatedAt'])
        self.assertEqual(cards[142]['createdAt'], '2026-12-20T14:02:11Z')

    def test_pr_state_and_ci_mapping(self):
        cases = [({'merged': True, 'state': 'merged', 'ci_status': 'failing'}, ('merged', 'failure')),
                 ({'merged': False, 'state': 'closed', 'ci_status': 'pending'}, ('closed', 'pending')),
                 ({'merged': False, 'state': 'open', 'ci_status': None}, ('open', 'unknown'))]
        for row, expected in cases:
            with self.subTest(row=row):
                view = board.pr_view(dict({'pr_number': 1, 'url': 'u'}, **row))
                self.assertEqual((view['state'], view['ci']), expected)

    def test_version_ignores_generated_at_and_follows_data(self):
        first = board.build_board(REPO, self.store.board_data(REPO, 30), 30, now=utc(2026, 12, 23, 22, 0))
        again = board.build_board(REPO, self.store.board_data(REPO, 30), 30, now=utc(2026, 12, 23, 23, 0))
        self.assertNotEqual(first['generatedAt'], again['generatedAt'])
        self.assertEqual(first['version'], again['version'])
        self.store.issues[0]['labels'] = 'state:done'
        moved = board.build_board(REPO, self.store.board_data(REPO, 30), 30)
        self.assertNotEqual(moved['version'], first['version'])

    def test_etag_304_when_version_is_current(self):
        version = self.get().json()['version']
        for header in ('"%s"' % version, 'W/"%s"' % version, '"stale", "%s"' % version):
            with self.subTest(header=header):
                response = self.get({'If-None-Match': header})
                self.assertEqual(response.status, 304)
                self.assertEqual(response.body, b'')
                self.assertEqual(response.header('ETag'), '"%s"' % version)

    def test_etag_200_after_a_change(self):
        version = self.get().json()['version']
        self.store.issues[0]['labels'] = 'state:blocked'
        response = self.get({'If-None-Match': '"%s"' % version})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()['issues'][1]['column'], 'blocked')

    def test_database_down_is_503(self):
        self.store.down = True
        response = self.get()
        self.assertEqual(response.status, 503)
        self.assertEqual(response.json()['error'], 'unavailable')

    def test_iso_accepts_naive_and_strings(self):
        self.assertEqual(board.iso(datetime.datetime(2026, 1, 2, 3, 4, 5)), '2026-01-02T03:04:05Z')
        self.assertEqual(board.iso('2026-01-02T03:04:05+00:00'), '2026-01-02T03:04:05Z')
        self.assertIsNone(board.iso(None))


if __name__ == '__main__':
    unittest.main()
