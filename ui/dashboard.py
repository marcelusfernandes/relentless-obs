"""`GET api/dashboard`: the overview indicators of the configured repo.

Overview totals and optional repository reports. Counts are integers; resolutionRate is a percentage with one
decimal; totalCost and costPerResolution are USD with two decimals. A value the data
cannot give (no runs yet, no resolved run) is null, never a made-up number. The
numbers come from the `ui_dashboard` view (ingest/ingest.py), the same formulas as
the overview dashboard of ingest/setup_metabase.py, limited to one repo.
"""
import decimal

# JSON key -> view column, in contract order.
FIELDS = (
    ('runs', 'runs', int),
    ('prs', 'prs', int),
    ('issues', 'issues', int),
    ('scores', 'scores', int),
    ('resolutionRate', 'resolution_rate', float),
    ('totalCost', 'total_cost', float),
    ('costPerResolution', 'cost_per_resolution', float),
    ('ciRework', 'ci_rework', int),
    ('toolErrors', 'tool_errors', int),
    ('turns', 'turns', int),
    ('turnCap', 'turn_cap', int),
)
# With no row at all the repo has no runs, PRs, issues or scores yet: those counts are 0.
ZERO_WITHOUT_DATA = ('runs', 'prs', 'issues', 'scores', 'ci_rework', 'tool_errors', 'turns', 'turn_cap')


def _number(value, kind):
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError('dashboard value is a boolean')
    if isinstance(value, decimal.Decimal) and not value.is_finite():
        return None
    return kind(value)


def build_dashboard(row):
    """The response body from one `ui_dashboard` row ({} or None: no data yet)."""
    row = row or {}
    out = {}
    for key, column, kind in FIELDS:
        value = row.get(column)
        if value is None and not row and column in ZERO_WITHOUT_DATA:
            value = 0
        out[key] = _number(value, kind)
    if 'reports' in row:
        out['reports'] = row['reports']
    return out
