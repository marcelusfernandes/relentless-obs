"""Single-writer locks for the ingest worker.

flock covers two processes in the same mount namespace (the worker and a
manual `docker compose exec`). The Postgres advisory lock covers two
containers. Both are non-blocking: the loser skips, it does not queue a
second run.
"""
import fcntl
import os

# Stable key. Not derived from a secret. One lock for the whole pipeline.
LOCK_KEY = 746563686


def try_flock(path):
    """Return an open file object holding an exclusive non-blocking lock, or None."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fh = open(path, 'a+')
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def try_advisory(conn, key=LOCK_KEY):
    with conn.cursor() as cur:
        cur.execute('SELECT pg_try_advisory_lock(%s)', (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def advisory_unlock(conn, key=LOCK_KEY):
    with conn.cursor() as cur:
        cur.execute('SELECT pg_advisory_unlock(%s)', (key,))
        row = cur.fetchone()
    return bool(row and row[0])
