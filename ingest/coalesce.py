"""Coalesce webhook refresh requests into one ingest run.

Events that arrive while the worker is idle are held until COALESCE_SECONDS
after the oldest pending request, then claimed together. A burst therefore
becomes one run. Events that arrive while a run is in progress stay pending
and become at most one follow-up run (AC-3: a burst of 10 is at most 2 runs).
With no pending requests the same worker runs a fallback every FALLBACK_SECONDS
so Langfuse changes are not stuck waiting for a GitHub delivery.
"""
import datetime

DEFAULT_WINDOW_S = 30
DEFAULT_FALLBACK_S = 300


def _aware(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.timezone.utc)
    return value


def plan(created_ats, now, last_run_at, window_s=DEFAULT_WINDOW_S, fallback_s=DEFAULT_FALLBACK_S, busy=False):
    """Return (action, wait_seconds).

    action is 'run', 'fallback', 'wait', 'idle', or 'busy'.
    'busy' models an in-flight run: the caller must not start another one.
    """
    now = _aware(now)
    if busy:
        return 'busy', min(5.0, float(window_s))
    if created_ats:
        oldest = _aware(min(created_ats))
        age = (now - oldest).total_seconds()
        if age >= window_s:
            return 'run', 0.0
        return 'wait', max(0.0, window_s - age)
    if last_run_at is None:
        return 'fallback', 0.0
    elapsed = (now - _aware(last_run_at)).total_seconds()
    if elapsed >= fallback_s:
        return 'fallback', 0.0
    return 'idle', max(0.0, fallback_s - elapsed)
