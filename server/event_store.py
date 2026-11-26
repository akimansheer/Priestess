from pathlib import Path
from sqlite3 import Connection

from .database import connect

RETAIN_COUNT = 5000
RETAIN_SECONDS = 30 * 24 * 60 * 60
BATCH_SIZE = 100


def bounds(conn: Connection, user_id: int) -> tuple[int, int]:
    floor, latest = conn.execute(
        """SELECT COALESCE((SELECT pruned_through FROM event_watermarks WHERE user_id = ?), 0),
                  COALESCE((SELECT MAX(id) FROM events WHERE user_id = ?), 0)""",
        (user_id, user_id),
    ).fetchone()
    return floor, max(floor, latest)


def prune(database: Path) -> None:
    with connect(database, write=True) as conn:
        conn.execute(
            """UPDATE synthesis_jobs SET status='failed', failure_code='audio_expired', audio_wav=NULL
               WHERE status='ready' AND expires_at <= unixepoch()"""
        )
        conn.execute(
            """CREATE TEMP TABLE event_prune AS
               WITH ordinary AS (
                   SELECT e.id, e.user_id, e.created_at,
                          ROW_NUMBER() OVER (PARTITION BY e.user_id ORDER BY e.id DESC) AS rank
                   FROM events e
                   WHERE NOT (e.kind='voice.ready' AND COALESCE(e.expires_at > unixepoch(), 0))
                   AND NOT EXISTS (
                       SELECT 1 FROM jobs j
                       WHERE e.kind IN ('message.created','reply.queued','reply.started','reply.failed')
                         AND j.message_id = CASE WHEN json_valid(e.payload)
                                                THEN json_extract(e.payload, '$.message_id') END
                         AND j.status IN ('pending','running')
                   ) AND NOT EXISTS (
                       SELECT 1 FROM device_actions a
                       WHERE e.kind = 'device.action' AND a.device_id = e.target_device_id
                         AND a.id = CASE WHEN json_valid(e.payload)
                                         THEN json_extract(e.payload, '$.action_id') END
                         AND a.executed_at IS NULL AND a.expires_at > unixepoch()
                   )
               )
               SELECT id, user_id FROM ordinary
               WHERE rank > ? OR created_at < unixepoch() - ?""",
            (RETAIN_COUNT, RETAIN_SECONDS),
        )
        conn.execute(
            """INSERT INTO event_watermarks(user_id, pruned_through)
               SELECT user_id, MAX(id) FROM event_prune GROUP BY user_id
               ON CONFLICT(user_id) DO UPDATE SET
                 pruned_through = MAX(event_watermarks.pruned_through, excluded.pruned_through)"""
        )
        conn.execute("DELETE FROM events WHERE id IN (SELECT id FROM event_prune)")


def replay(database: Path, user_id: int, device_id: int, cursor: int):
    with connect(database) as conn:
        if not conn.execute(
            "SELECT 1 FROM devices WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (device_id, user_id),
        ).fetchone():
            return "device.revoked", []
        floor, latest = bounds(conn, user_id)
        if not floor <= cursor <= latest:
            return "stream.reset", []
        rows = conn.execute(
            """SELECT id, kind, payload, expires_at FROM events WHERE user_id = ? AND id > ?
               AND (target_device_id IS NULL OR target_device_id = ?)
               AND (expires_at IS NULL OR expires_at > unixepoch())
               ORDER BY id LIMIT ?""",
            (user_id, cursor, device_id, BATCH_SIZE),
        ).fetchall()
        return None, rows


def read_live_batch(database: Path, cursor: int):
    with connect(database) as conn:
        active = {row[0] for row in conn.execute("SELECT id FROM devices WHERE revoked_at IS NULL")}
        rows = conn.execute(
            """SELECT id, user_id, target_device_id, kind, payload, expires_at,
                      expires_at IS NULL OR expires_at > unixepoch() AS deliverable
               FROM events WHERE id > ? ORDER BY id LIMIT ?""",
            (cursor, BATCH_SIZE),
        ).fetchall()
        return active, rows
