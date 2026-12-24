"""Board UI: `GET api/dashboard` (overview indicators of the configured repo)."""
import decimal
import json
import unittest

from ui.dashboard import build_dashboard
from ui_fakes import REPO, make_app, sign_in, write_headers

KEYS = ['runs', 'prs', 'issues', 'scores', 'resolutionRate', 'totalCost', 'costPerResolution', 'ciRework',
        'toolErrors', 'turns', 'turnCap']
D = decimal.Decimal


def view_row(**extra):
    row = {'runs': 26, 'prs': 69, 'issues': 104, 'scores': 548, 'resolution_rate': D('61.5'), 'total_cost': D('18.57'),
           'cost_per_resolution': D('1.16'), 'ci_rework': 28, 'tool_errors': 96, 'turns': 1837, 'turn_cap': 2}
    row.update(extra)
    return row


class PayloadTests(unittest.TestCase):
    def test_flat_numbers_in_contract_order(self):
        body = build_dashboard(view_row())
        self.assertEqual(list(body), KEYS)
        self.assertEqual(body, {'runs': 26, 'prs': 69, 'issues': 104, 'scores': 548, 'resolutionRate': 61.5,
                                'totalCost': 18.57, 'costPerResolution': 1.16, 'ciRework': 28, 'toolErrors': 96,
                                'turns': 1837, 'turnCap': 2})
        self.assertEqual(json.loads(json.dumps(body)), body)

    def test_values_the_data_cannot_give_are_null(self):
        body = build_dashboard(view_row(runs=0, resolution_rate=None, total_cost=None, cost_per_resolution=None,
                                        ci_rework=0, tool_errors=0, turns=0, turn_cap=0))
        self.assertIsNone(body['resolutionRate'])
        self.assertIsNone(body['totalCost'])
        self.assertIsNone(body['costPerResolution'])
        self.assertEqual((body['runs'], body['prs'], body['turnCap']), (0, 69, 0))

    def test_no_row_means_no_data_yet(self):
        for row in ({}, None):
            body = build_dashboard(row)
            self.assertEqual([body[k] for k in ('runs', 'prs', 'issues', 'scores', 'ciRework', 'toolErrors', 'turns',
                                                'turnCap')], [0] * 8)
            self.assertEqual([body[k] for k in ('resolutionRate', 'totalCost', 'costPerResolution')], [None] * 3)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.app, self.store, _http = make_app()
        self.store.dashboards[REPO] = view_row()
        self.store.dashboards['OTHER/REPO'] = view_row(runs=999)

    def test_needs_a_session(self):
        response = self.app.handle('GET', '/api/dashboard', [])
        self.assertEqual(response.status, 401)
        self.assertNotIn(('dashboard', REPO), self.store.calls)

    def test_signed_in_reads_the_configured_repo_only(self):
        cookies, _csrf = sign_in(self.app)
        response = self.app.handle('GET', '/api/dashboard', cookies)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header('Cache-Control'), 'no-store')
        self.assertEqual(response.json()['runs'], 26)
        self.assertEqual(response.json()['totalCost'], 18.57)
        self.assertIn(('dashboard', REPO), self.store.calls)
        self.assertNotIn(('dashboard', 'OTHER/REPO'), self.store.calls)

    def test_database_down_is_503(self):
        cookies, _csrf = sign_in(self.app)
        self.store.down = True
        response = self.app.handle('GET', '/api/dashboard', cookies)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.json()['error'], 'unavailable')

    def test_post_is_not_a_route(self):
        cookies, csrf = sign_in(self.app)
        response = self.app.handle('POST', '/api/dashboard', write_headers(cookies, csrf), b'{}')
        self.assertEqual(response.status, 404)


if __name__ == '__main__':
    unittest.main()
