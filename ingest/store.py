"""Postgres access for the webhook, the worker, and the judge.

Functions do not commit. The caller owns the transaction so the advisory lock
(session-level) survives the commits the worker makes around a run.
"""
import os

import psycopg2

try:
    from schema import apply_extra_schema, check_ui_role
except ImportError:
    from ingest.schema import apply_extra_schema, check_ui_role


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
    """Common migration, committed here; then the obs_ui check in its own transaction.

    The role check never raises, so a refused obs_ui cannot stop the webhook or the
    worker (A12)."""
    with conn.cursor() as cur:
        apply_extra_schema(cur)
    conn.commit()
    check_ui_role(conn)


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
    """Session rows the judge uses. pr_state 'merged' means the PR merged.

    has_verdict is false when the session never called apply_review_verdict, so the
    judge can skip it without a Langfuse fetch.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.session_id, r.pr_state, r.ended_at, r.issue_title,
                   (SELECT p.title FROM prs p
                     WHERE p.repo = r.repo AND p.pr_number = r.pr_number
                     LIMIT 1),
                   EXISTS (SELECT 1 FROM tool_usage t
                            WHERE t.session_id = r.session_id
                              AND t.tool = 'apply_review_verdict' AND t.calls > 0)
            FROM runs r
            """
        )
        rows = cur.fetchall()
    out = []
    for session_id, pr_state, ended_at, issue_title, pr_title, has_verdict in rows:
        state = pr_state or ''
        out.append({
            'session_id': session_id,
            'pr_state': state,
            'pr_merged': state.lower() == 'merged',
            'last_observation_at': ended_at,
            'pr_title': pr_title or issue_title or '',
            'has_verdict': bool(has_verdict),
        })
    return out


def load_judge_state(conn):
    """key -> {status, attempts, next_retry_at}. status is applied, retry, or gave_up."""
    with conn.cursor() as cur:
        cur.execute(
            'SELECT session_id, prompt_sha, model_id, status, attempts, next_retry_at FROM judge_applied'
        )
        rows = cur.fetchall()
    out = {}
    for session_id, prompt_sha, model_id, status, attempts, next_retry_at in rows:
        out[(session_id, prompt_sha, model_id)] = {
            'status': status or 'applied',
            'attempts': attempts or 0,
            'next_retry_at': next_retry_at,
        }
    return out


def load_judge_keys(conn):
    return {key for key, info in load_judge_state(conn).items() if info.get('status') == 'applied'}


def record_judge(conn, key, answer):
    session_id, prompt_sha, model_id = key
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO judge_applied (session_id, prompt_sha, model_id, value, comment, status, next_retry_at, error)
            VALUES (%s, %s, %s, %s, %s, 'applied', NULL, NULL)
            ON CONFLICT (session_id, prompt_sha, model_id)
            DO UPDATE SET value = EXCLUDED.value, comment = EXCLUDED.comment, created_at = now(),
                          status = 'applied', next_retry_at = NULL, error = NULL
            """,
            (session_id, prompt_sha, model_id, answer.get('value'), (answer.get('comment') or '')[:2000]),
        )


def record_judge_failure(conn, key, rec):
    session_id, prompt_sha, model_id = key
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO judge_applied (
              session_id, prompt_sha, model_id, attempts, next_retry_at, status, error
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (session_id, prompt_sha, model_id)
            DO UPDATE SET attempts = EXCLUDED.attempts, next_retry_at = EXCLUDED.next_retry_at,
                          status = EXCLUDED.status, error = EXCLUDED.error
            """,
            (
                session_id, prompt_sha, model_id, rec.get('attempts') or 0,
                rec.get('next_retry_at'), rec.get('status') or 'retry', (rec.get('error') or '')[:500],
            ),
        )


def cursor_names(repo):
    """Cursor rows are per repository: ('github:<repo>', 'langfuse:<repo>')."""
    suffix = ':%s' % str(repo).lower() if repo else ''
    return 'github' + suffix, 'langfuse' + suffix


def record_cursors(conn, github_cursor, langfuse_cursor, repo=None):
    names = cursor_names(repo)
    with conn.cursor() as cur:
        for name, value in ((names[0], github_cursor), (names[1], langfuse_cursor)):
            cur.execute(
                """
                INSERT INTO ingest_cursors (name, cursor)
                VALUES (%s, %s)
                ON CONFLICT (name) DO UPDATE SET cursor = EXCLUDED.cursor, updated_at = now()
                """,
                (name, value),
            )
