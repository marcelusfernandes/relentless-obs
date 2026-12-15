"""Postgres access for the webhook, the worker, and the judge.

Functions do not commit. The caller owns the transaction so the advisory lock
(session-level) survives the commits the worker makes around a run.
"""
import os

import psycopg2

try:
    from schema import apply_extra_schema
except ImportError:
    from ingest.schema import apply_extra_schema


def connect(application_name):
    return psycopg2.connect(
        host=os.environ['PG_HOST'],
        user=os.environ['PG_USER'],
        password=os.environ['PG_PASSWORD'],
        dbname=os.environ['PG_DB'],
        connect_timeout=15,
        application_name=application_name,
    )


def ensure_schema(conn):
    with conn.cursor() as cur:
        apply_extra_schema(cur)


def insert_pending(conn, delivery_id, event, repo):
    """Insert a pending refresh. Return False when delivery_id already exists."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO refresh_requests (delivery_id, event, repo)
            VALUES (%s, %s, %s)
            ON CONFLICT (delivery_id) DO NOTHING
            RETURNING id
            """,
            (delivery_id, event, repo),
        )
        return cur.fetchone() is not None


def list_pending(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, created_at FROM refresh_requests WHERE status = 'pending' ORDER BY created_at, id"
        )
        return cur.fetchall()


def reclaim_running(conn):
    """Rows left 'running' by a crashed worker. Call only while holding the advisory lock."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE refresh_requests
               SET status = 'pending', started_at = NULL
             WHERE status = 'running'
            RETURNING id
            """
        )
        return [row[0] for row in cur.fetchall()]


def claim_pending(conn):
    """Mark every currently pending row running. Rows inserted later stay pending."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE refresh_requests
               SET status = 'running', started_at = now()
             WHERE status = 'pending'
            RETURNING id
            """
        )
        return [row[0] for row in cur.fetchall()]


def finish_requests(conn, ids, status, error=None):
    if not ids:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE refresh_requests
               SET status = %s, finished_at = now(), error = %s
             WHERE id = ANY(%s)
            """,
            (status, error, list(ids)),
        )


def start_run(conn, reason, request_ids):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingest_runs (reason, status, request_ids)
            VALUES (%s, 'running', %s)
            RETURNING id
            """,
            (reason, list(request_ids or [])),
        )
        return cur.fetchone()[0]


def finish_run(conn, run_id, status, error=None):
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingest_runs
               SET status = %s, finished_at = now(), error = %s
             WHERE id = %s
            """,
            (status, error, run_id),
        )


def last_run_at(conn):
    with conn.cursor() as cur:
        cur.execute('SELECT max(started_at) FROM ingest_runs')
        row = cur.fetchone()
    return row[0] if row else None


def load_run_sessions(conn):
    """Session rows the judge uses. pr_state 'merged' means the PR merged."""
    with conn.cursor() as cur:
        cur.execute('SELECT session_id, pr_state, ended_at FROM runs')
        rows = cur.fetchall()
    out = []
    for session_id, pr_state, ended_at in rows:
        state = pr_state or ''
        out.append({
            'session_id': session_id,
            'pr_state': state,
            'pr_merged': state.lower() == 'merged',
            'last_observation_at': ended_at,
        })
    return out


def load_judge_keys(conn):
    with conn.cursor() as cur:
        cur.execute('SELECT session_id, prompt_sha, model_id FROM judge_applied')
        return {(row[0], row[1], row[2]) for row in cur.fetchall()}


def record_judge(conn, key, answer):
    session_id, prompt_sha, model_id = key
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO judge_applied (session_id, prompt_sha, model_id, value, comment)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (session_id, prompt_sha, model_id)
            DO UPDATE SET value = EXCLUDED.value, comment = EXCLUDED.comment, created_at = now()
            """,
            (session_id, prompt_sha, model_id, answer.get('value'), (answer.get('comment') or '')[:2000]),
        )


def record_cursors(conn, github_cursor, langfuse_cursor):
    with conn.cursor() as cur:
        for name, value in (('github', github_cursor), ('langfuse', langfuse_cursor)):
            cur.execute(
                """
                INSERT INTO ingest_cursors (name, cursor)
                VALUES (%s, %s)
                ON CONFLICT (name) DO UPDATE SET cursor = EXCLUDED.cursor, updated_at = now()
                """,
                (name, value),
            )
