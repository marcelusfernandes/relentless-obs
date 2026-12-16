"""Single ingest worker.

Compose runs one container. Each cycle holds flock and a Postgres advisory
lock, then runs incremental ingest, the deterministic scorer, and the judge.
Webhook rows are coalesced (see ingest.coalesce). With nothing pending, the
same loop runs a fallback every FALLBACK_SECONDS (default 300) so Langfuse
updates land without a GitHub event.

The judge subprocess is the only step that can spend model tokens, and only
for closed sessions that do not already have a judgement (AC-8).
"""
import argparse
import datetime
import os
import signal
import subprocess
import sys
import time

try:
    from coalesce import plan
    from lock import advisory_unlock, try_advisory, try_flock
    from store import (
        claim_pending,
        connect,
        ensure_schema,
        finish_requests,
        finish_run,
        last_run_at,
        list_pending,
        reclaim_running,
        start_run,
    )
except ImportError:
    from ingest.coalesce import plan
    from ingest.lock import advisory_unlock, try_advisory, try_flock
    from ingest.store import (
        claim_pending,
        connect,
        ensure_schema,
        finish_requests,
        finish_run,
        last_run_at,
        list_pending,
        reclaim_running,
        start_run,
    )

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STDERR_TAIL = 1500
STOP = False


def _stop(signum, _frame):
    global STOP
    STOP = True
    sys.stderr.write('[worker] signal %s, stopping\n' % signum)


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def decide(conn, now=None, busy=False):
    rows = list_pending(conn)
    last = last_run_at(conn)
    window = int(os.environ.get('COALESCE_SECONDS', '30'))
    fallback = int(os.environ.get('FALLBACK_SECONDS', '300'))
    action, wait_s = plan([row[1] for row in rows], now or _utcnow(), last, window, fallback, busy=busy)
    return action, wait_s


def run_pipeline(full=False):
    timeout = int(os.environ.get('INGEST_RUN_TIMEOUT', '1800'))
    ingest_cmd = [sys.executable, os.path.join(ROOT, 'ingest', 'ingest.py'), '--incremental']
    if full or os.environ.get('INGEST_FULL') == '1':
        ingest_cmd.append('--full')
    cmds = [
        ingest_cmd,
        [sys.executable, os.path.join(ROOT, 'scorer', 'score_dogfood.py')],
        [sys.executable, '-m', 'scorer.judge_runner'],
    ]
    env = os.environ.copy()
    env['PYTHONPATH'] = ROOT + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    for cmd in cmds:
        run_step(cmd, env, timeout)


def run_step(cmd, env, timeout):
    """Run one pipeline step. Its stderr is still echoed to the container log,
    and its tail rides on the raised error so ingest_runs.error says why it failed."""
    p = subprocess.run(cmd, cwd=ROOT, env=env, timeout=timeout, stderr=subprocess.PIPE, text=True)
    if p.stderr:
        sys.stderr.write(p.stderr)
        sys.stderr.flush()
    if p.returncode != 0:
        raise subprocess.CalledProcessError(p.returncode, cmd, stderr=p.stderr)


def error_text(exc):
    text = '%s: %s' % (type(exc).__name__, exc)
    tail = getattr(exc, 'stderr', None) or ''
    if isinstance(tail, bytes):
        tail = tail.decode('utf-8', 'replace')
    tail = tail.strip()
    if tail:
        text += '\nstderr tail:\n' + tail[-STDERR_TAIL:]
    return text[:2000]


def execute(conn, reason, full=False):
    """Claim pending rows, run the pipeline, mark them done or error.

    Returns the error text, or None on success. The caller holds the locks.
    """
    reclaim_running(conn)
    ids = claim_pending(conn)
    run_id = start_run(conn, reason, ids)
    conn.commit()
    try:
        run_pipeline(full=full)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        text = error_text(exc)
        finish_requests(conn, ids, 'error', text)
        finish_run(conn, run_id, 'error', text)
        conn.commit()
        sys.stderr.write('[worker] %s run failed: %s\n' % (reason, text.splitlines()[0][:300]))
        return text
    finish_requests(conn, ids, 'done', None)
    finish_run(conn, run_id, 'done', None)
    conn.commit()
    sys.stderr.write('[worker] %s run done requests=%d\n' % (reason, len(ids)))
    return None


def _acquire(conn):
    flock_path = os.environ.get('INGEST_LOCK_PATH', '/tmp/relentless-obs-ingest.lock')
    fh = try_flock(flock_path)
    if fh is None:
        return None, None
    if not try_advisory(conn):
        fh.close()
        return None, None
    return fh, conn


def _release(fh, conn):
    if conn is not None:
        try:
            advisory_unlock(conn)
            conn.commit()
        except Exception:
            sys.stderr.write('[worker] advisory unlock failed\n')
    if fh is not None:
        fh.close()


def run_once(full=False):
    conn = connect('obs-worker')
    fh = None
    try:
        ensure_schema(conn)
        conn.commit()
        fh, held = _acquire(conn)
        if held is None:
            sys.stderr.write('[worker] another run holds the lock; skipping\n')
            return 0
        reason = 'manual-full' if full else 'manual'
        err = execute(conn, reason, full=full)
        return 1 if err else 0
    finally:
        _release(fh, conn)
        conn.close()


def _sleep(seconds):
    end = time.time() + max(0.0, seconds)
    while not STOP and time.time() < end:
        time.sleep(min(1.0, end - time.time()))


def _ensure_once(conn, ready):
    """Schema is created when the process starts, not on every delivery or cycle."""
    if ready[0]:
        return
    ensure_schema(conn)
    conn.commit()
    ready[0] = True


def serve():
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    sys.stderr.write('[worker] loop started\n')
    ready = [False]
    while not STOP:
        try:
            conn = connect('obs-worker')
        except Exception:
            sys.stderr.write('[worker] postgres not reachable\n')
            _sleep(5)
            continue
        fh = None
        try:
            _ensure_once(conn, ready)
            action, wait_s = decide(conn)
            if action in ('wait', 'idle'):
                _sleep(min(wait_s, 5.0))
                continue
            fh, held = _acquire(conn)
            if held is None:
                _sleep(5)
                continue
            # Re-read under the lock so a burst that landed during the wait is one claim.
            action, _wait = decide(conn)
            if action == 'wait':
                continue
            if action == 'idle':
                continue
            reason = 'webhook' if action == 'run' else 'fallback'
            execute(conn, reason)
        except Exception as exc:
            sys.stderr.write('[worker] cycle error: %s\n' % type(exc).__name__)
            _sleep(5)
        finally:
            _release(fh, conn)
            conn.close()
    sys.stderr.write('[worker] stopped\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description='On-host ingest worker')
    ap.add_argument('--once', action='store_true', help='run one cycle and exit (manual)')
    ap.add_argument('--full', action='store_true', help='with --once, ignore the incremental cache')
    args = ap.parse_args(argv)
    if args.once:
        return run_once(full=args.full)
    serve()
    return 0


if __name__ == '__main__':
    sys.exit(main())
