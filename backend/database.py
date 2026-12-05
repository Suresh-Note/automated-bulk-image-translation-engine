"""Store batches, image jobs, and attempts in SQLite."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
from time import time
from typing import Iterator


_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    source_language TEXT NOT NULL DEFAULT 'auto',
    target_language TEXT NOT NULL,
    request_key TEXT UNIQUE,
    request_body TEXT NOT NULL,
    status TEXT NOT NULL,
    pause_kind TEXT,
    pause_reason TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    batch_id TEXT NOT NULL REFERENCES batches(id),
    position INTEGER NOT NULL,
    filename TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    retries INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL DEFAULT 0,
    error TEXT,
    output_path TEXT,
    output_hash TEXT,
    PRIMARY KEY (batch_id, position)
);
CREATE TABLE IF NOT EXISTS attempts (
    batch_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    number INTEGER NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    outcome TEXT,
    message TEXT,
    PRIMARY KEY (batch_id, position, number),
    FOREIGN KEY (batch_id, position) REFERENCES jobs(batch_id, position)
);
CREATE INDEX IF NOT EXISTS jobs_source_idx ON jobs(source_hash, status);
CREATE TABLE IF NOT EXISTS batch_requests (
    request_key TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES batches(id),
    request_body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    monthly_quota INTEGER NOT NULL,
    valid_after INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS revoked_sessions (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS member_sessions (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES members(id)
);
CREATE TABLE IF NOT EXISTS queue_turns (
    owner_id TEXT PRIMARY KEY,
    last_turn INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS language_presets (
    owner_id TEXT NOT NULL,
    source TEXT NOT NULL COLLATE NOCASE,
    target TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY(owner_id, source, target)
);
"""


# Order one ready batch per owner before any second batch from the same owner.
# Priority orders batches within a workspace and breaks ties for first turns.
_READY_BATCHES = """
    WITH ready AS (
        SELECT b.id, b.source_language, b.target_language, b.owner_id, b.priority, b.created_at,
               coalesce(t.last_turn, 0) AS last_turn,
               row_number() OVER (PARTITION BY b.owner_id ORDER BY b.priority DESC, b.created_at, b.id) AS owner_rank
        FROM batches b LEFT JOIN queue_turns t ON t.owner_id=b.owner_id
        WHERE b.status IN ('queued','running') AND b.cancel_requested=0
          AND (b.owner_id='' OR b.owner_id=:admin OR EXISTS (
              SELECT 1 FROM members m WHERE m.id=b.owner_id AND m.enabled=1
          ))
          AND EXISTS (SELECT 1 FROM jobs j WHERE j.batch_id=b.id AND j.status='pending' AND j.ready_at<=:now)
          AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.batch_id=b.id AND j.status='running')
    )
    SELECT id, source_language, target_language, owner_id FROM ready
    ORDER BY owner_rank, last_turn, priority DESC, created_at, id
"""


class MemberLimitError(ValueError):
    pass


def month_start() -> float:
    return datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rw" if write else "ro"
        uri = self.path.resolve().as_uri() + f"?mode={mode}"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection

    def initialize(self) -> None:
        with closing(sqlite3.connect(self.path, timeout=10)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_SCHEMA)
        additions = {
            "batches": {
                "manifest_hash": "TEXT", "source_language": "TEXT NOT NULL DEFAULT 'auto'",
                "owner_id": "TEXT NOT NULL DEFAULT ''",
                "priority": "INTEGER NOT NULL DEFAULT 0",
                "cancel_requested": "INTEGER NOT NULL DEFAULT 0",
                "artifacts_expired_at": "REAL",
                "artifacts_cleaned": "INTEGER NOT NULL DEFAULT 0",
            },
            "jobs": {
                "error_code": "TEXT", "evidence": "TEXT NOT NULL DEFAULT '{}'",
                "reviewed_at": "REAL", "review_note": "TEXT",
            },
            "attempts": {"error_code": "TEXT", "evidence": "TEXT NOT NULL DEFAULT '{}'"},
        }
        with self._transaction(write=True) as connection:
            for table, columns in additions.items():
                existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
                for name, declaration in columns.items():
                    if name not in existing:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
            connection.execute(
                """CREATE INDEX IF NOT EXISTS batch_manifest_idx
                   ON batches(manifest_hash, status)"""
            )
            connection.execute("CREATE INDEX IF NOT EXISTS batch_owner_idx ON batches(owner_id, created_at DESC, id)")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_queue_idx ON jobs(batch_id, status, ready_at)")

    def audit_unverified_results(self) -> set[str]:
        """Invalidate old successes that never received a visual review."""
        affected = set()
        with self._transaction(write=True) as connection:
            rows = connection.execute(
                """SELECT batch_id, position, source_hash, output_hash, output_path
                   FROM jobs WHERE status IN ('succeeded', 'reused') AND reviewed_at IS NULL"""
            ).fetchall()
            for row in rows:
                identical = bool(row["output_hash"] and row["source_hash"] == row["output_hash"])
                has_file = bool(row["output_path"] and row["output_hash"])
                error_code = "UNCHANGED_OUTPUT" if identical else "DOWNLOAD_FAILED" if not has_file else None
                message = (
                    "The earlier output was byte-for-byte identical to the input." if identical
                    else "The earlier result has no recorded output file." if not has_file
                    else None
                )
                evidence = {
                    "legacy_unverified": True,
                    "original_sha256": row["source_hash"],
                    "output_sha256": row["output_hash"],
                }
                if identical:
                    evidence.update(byte_identical=True, pixels_identical=True,
                                    rejected_output_path=row["output_path"])
                connection.execute(
                    """UPDATE jobs SET status=?, error_code=?, error=?, output_path=?, evidence=?
                       WHERE batch_id=? AND position=?""",
                    ("failed" if error_code else "needs_review", error_code, message,
                     None if error_code else row["output_path"], json.dumps(evidence),
                     row["batch_id"], row["position"]),
                )
                affected.add(row["batch_id"])
            for batch_id in affected:
                self._refresh_batch(connection, batch_id, time())
        return affected

    def recover(self) -> None:
        with self._transaction(write=True) as connection:
            now = time()
            connection.execute(
                """UPDATE attempts SET finished_at=?, outcome='interrupted'
                   WHERE finished_at IS NULL""",
                (now,),
            )
            connection.execute(
                """UPDATE jobs SET status='pending', ready_at=0
                   WHERE status='running'"""
            )
            cancelled = connection.execute(
                "SELECT id FROM batches WHERE cancel_requested=1 AND status IN ('queued','running','paused') AND coalesce(pause_kind,'')<>'provider'"
            ).fetchall()
            for row in cancelled:
                connection.execute("UPDATE jobs SET status='cancelled' WHERE batch_id=? AND status='pending'", (row["id"],))
                self._refresh_batch(connection, row["id"], now)
            connection.execute("UPDATE batches SET status='queued' WHERE status='running'")

    def owns_batch(self, batch_id: str, owner: str) -> bool:
        with self._transaction() as connection:
            return connection.execute(
                "SELECT 1 FROM batches WHERE id=? AND owner_id=?", (batch_id, owner)
            ).fetchone() is not None

    def member(self, owner: str) -> dict | None:
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM members WHERE id=?", (owner,)).fetchone()
            return dict(row) if row else None

    def add_member(self, owner: str, email: str, quota: int, capacity: int, *, idempotent: bool = False) -> None:
        with self._transaction(write=True) as connection:
            if idempotent and connection.execute("SELECT 1 FROM members WHERE id=?", (owner,)).fetchone():
                return
            if connection.execute("SELECT COUNT(*) FROM members WHERE enabled=1").fetchone()[0] >= capacity:
                raise MemberLimitError("Member capacity has been reached.")
            connection.execute("INSERT INTO members(id, email, monthly_quota) VALUES (?, ?, ?)", (owner, email, quota))

    def update_member(self, owner: str, enabled: bool | None, quota: int | None, capacity: int) -> bool:
        with self._transaction(write=True) as connection:
            member = connection.execute("SELECT enabled FROM members WHERE id=?", (owner,)).fetchone()
            if member is None:
                return False
            if enabled and not member["enabled"] and connection.execute(
                "SELECT COUNT(*) FROM members WHERE enabled=1"
            ).fetchone()[0] >= capacity:
                raise MemberLimitError("Member capacity has been reached.")
            connection.execute(
                """UPDATE members SET enabled=coalesce(?, enabled), monthly_quota=coalesce(?, monthly_quota),
                   valid_after=CASE WHEN ?=0 THEN max(valid_after, ?) ELSE valid_after END WHERE id=?""",
                (enabled, quota, enabled, int(time()), owner),
            )
            if enabled is False:
                self._revoke_member_sessions(connection, owner)
            return True

    def reset_member_sessions(self, owner: str) -> None:
        with self._transaction(write=True) as connection:
            connection.execute("UPDATE members SET valid_after=? WHERE id=?", (int(time()), owner))
            self._revoke_member_sessions(connection, owner)

    def _revoke_member_sessions(self, connection: sqlite3.Connection, owner: str) -> None:
        connection.execute("INSERT OR IGNORE INTO revoked_sessions SELECT id, owner_id FROM member_sessions WHERE owner_id=?", (owner,))
        connection.execute("DELETE FROM member_sessions WHERE owner_id=?", (owner,))

    def remember_member_session(self, session: str, owner: str) -> None:
        with self._transaction() as connection:
            known = connection.execute("SELECT 1 FROM member_sessions WHERE id=?", (session,)).fetchone()
        if not known:
            with self._transaction(write=True) as connection:
                connection.execute("INSERT OR IGNORE INTO member_sessions VALUES (?, ?)", (session, owner))

    def session_revoked(self, session: str) -> bool:
        with self._transaction() as connection:
            return connection.execute("SELECT 1 FROM revoked_sessions WHERE id=?", (session,)).fetchone() is not None

    def revoke_session(self, session: str, owner: str) -> None:
        with self._transaction(write=True) as connection:
            connection.execute("INSERT OR IGNORE INTO revoked_sessions VALUES (?, ?)", (session, owner))
            connection.execute("DELETE FROM member_sessions WHERE id=? AND owner_id=?", (session, owner))

    def _queue_states(self, connection: sqlite3.Connection, admin: str, provider_paused: bool) -> dict[str, dict]:
        positions = {} if provider_paused else {
            row["id"]: position for position, row in enumerate(connection.execute(
                _READY_BATCHES, {"admin": admin, "now": time()},
            ), start=1)
        }
        states = {}
        for row in connection.execute(
            """SELECT b.id, b.status, b.owner_id, coalesce(m.enabled, 0) AS enabled,
                      EXISTS (SELECT 1 FROM jobs j WHERE j.batch_id=b.id AND j.status='running') AS processing
               FROM batches b LEFT JOIN members m ON m.id=b.owner_id
               WHERE b.status IN ('queued','running','paused')"""
        ):
            position = positions.get(row["id"])
            if row["processing"]:
                state = "processing"
            elif row["status"] == "paused":
                state = "paused"
            elif row["owner_id"] not in {"", admin} and not row["enabled"]:
                state = "member_disabled"
            elif provider_paused:
                state = "provider_paused"
            else:
                state = "waiting" if position is not None else "retry_wait"
            states[row["id"]] = {"state": state, "position": position}
        return states

    def dashboard(self, admin: str = "") -> dict:
        with self._transaction() as connection:
            members = [dict(row) for row in connection.execute(
                """SELECT m.id, m.email, m.enabled, m.monthly_quota,
                   (SELECT COUNT(*) FROM jobs j JOIN batches b ON b.id=j.batch_id
                    WHERE b.owner_id=m.id AND b.created_at>=?) AS used
                   FROM members m ORDER BY m.email""", (month_start(),),
            )]
            counts = dict(connection.execute(
                """SELECT j.status, COUNT(*) FROM jobs j JOIN batches b ON b.id=j.batch_id
                   WHERE b.owner_id<>'' GROUP BY j.status"""
            ))
            batches = [dict(row) for row in connection.execute(
                """SELECT b.id, b.owner_id, b.status, b.priority, b.created_at, m.email,
                   COUNT(j.position) AS total,
                   SUM(CASE WHEN j.status IN ('pending','running') THEN 0 ELSE 1 END) AS processed
                   FROM batches b JOIN jobs j ON j.batch_id=b.id LEFT JOIN members m ON m.id=b.owner_id
                   WHERE b.owner_id<>'' AND b.status NOT IN ('queued','running','paused')
                   GROUP BY b.id ORDER BY b.created_at DESC LIMIT 50"""
            )]
            queue_states = self._queue_states(connection, admin, self._provider_pause(connection) is not None)
            queue = [dict(row) | {"queue": queue_states[row["id"]]} for row in connection.execute(
                """SELECT b.id, b.status, b.priority, b.created_at, (b.owner_id<>'' AND b.cancel_requested=0) AS can_prioritize,
                   CASE WHEN b.owner_id='' THEN 'Local workspace' ELSE m.email END AS email,
                   COUNT(j.position) AS total,
                   SUM(CASE WHEN j.status IN ('pending','running') THEN 0 ELSE 1 END) AS processed
                   FROM batches b JOIN jobs j ON j.batch_id=b.id LEFT JOIN members m ON m.id=b.owner_id
                   WHERE b.status IN ('queued','running','paused') GROUP BY b.id ORDER BY b.created_at, b.id"""
            )]
            queue.sort(key=lambda batch: (
                batch["queue"]["state"] != "processing",
                batch["queue"]["position"] is None,
                batch["queue"]["position"] or 0,
            ))
            return {"members": members, "counts": counts, "batches": batches, "queue": queue}

    def batch_by_key(self, key: str, owner: str = "") -> sqlite3.Row | None:
        with self._transaction() as connection:
            return connection.execute(
                """SELECT id, request_body FROM batches WHERE request_key=? AND owner_id=?
                   UNION ALL SELECT b.id, r.request_body FROM batch_requests r JOIN batches b ON b.id=r.batch_id
                   WHERE r.request_key=? AND b.owner_id=? LIMIT 1""",
                (key, owner, key, owner),
            ).fetchone()

    def active_batch_for_manifest(self, manifest: str, owner: str = "") -> str | None:
        with self._transaction() as connection:
            row = connection.execute(
                """SELECT id FROM batches WHERE manifest_hash=? AND owner_id=?
                   AND artifacts_expired_at IS NULL AND cancel_requested=0
                   AND status IN ('queued', 'running', 'paused', 'needs_review')
                   ORDER BY created_at, id LIMIT 1""",
                (manifest, owner),
            ).fetchone()
            return row["id"] if row is not None else None

    def associate_request(self, key: str, batch_id: str, request_body: str) -> None:
        with self._transaction(write=True) as connection:
            connection.execute("INSERT INTO batch_requests VALUES (?, ?, ?)", (key, batch_id, request_body))

    @staticmethod
    def _remaining_images(connection: sqlite3.Connection, owner: str) -> int:
        row = connection.execute(
            """SELECT monthly_quota - (SELECT COUNT(*) FROM jobs j JOIN batches b ON b.id=j.batch_id
               WHERE b.owner_id=? AND b.created_at>=?) FROM members WHERE id=? AND enabled=1""",
            (owner, month_start(), owner),
        ).fetchone()
        if row is None:
            raise MemberLimitError("Your workspace access is disabled.")
        return max(0, row[0])

    def remaining_images(self, owner: str) -> int:
        with self._transaction() as connection:
            return self._remaining_images(connection, owner)

    def create_batch(
        self, batch_id: str, target: str, request_key: str | None,
        request_body: str, inputs: list[tuple[str, str]], manifest_hash: str,
        *, source_language: str = "auto", owner: str = "", enforce_quota: bool = False,
    ) -> None:
        now = time()
        with self._transaction(write=True) as connection:
            if enforce_quota:
                remaining = self._remaining_images(connection, owner)
                if len(inputs) > remaining:
                    raise MemberLimitError(f"Monthly image quota reached. Images remaining this month: {remaining}.")
            connection.execute(
                """INSERT INTO batches
                   (id, target_language, request_key, request_body, status, created_at, updated_at,
                    manifest_hash, source_language, owner_id)
                   VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)""",
                (batch_id, target, request_key, request_body, now, now, manifest_hash, source_language, owner),
            )
            connection.executemany(
                "INSERT INTO jobs(batch_id, position, filename, source_hash) VALUES (?, ?, ?, ?)",
                [(batch_id, index, filename, digest)
                 for index, (filename, digest) in enumerate(inputs, start=1)],
            )

    def claim(self, admin: str = "") -> dict | None:
        now = time()
        with self._transaction(write=True) as connection:
            if self._provider_pause(connection) or connection.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
                return None
            batch = connection.execute(
                _READY_BATCHES + " LIMIT 1", {"admin": admin, "now": now},
            ).fetchone()
            if batch is None:
                return None
            job = connection.execute(
                """UPDATE jobs SET status='running', attempts=attempts+1
                   WHERE batch_id=? AND position=(
                       SELECT position FROM jobs WHERE batch_id=? AND status='pending'
                         AND ready_at<=? ORDER BY position LIMIT 1
                   )
                   RETURNING *""",
                (batch["id"], batch["id"], now),
            ).fetchone()
            if job is None:
                return None
            connection.execute(
                """INSERT INTO queue_turns(owner_id, last_turn)
                   VALUES (?, (SELECT coalesce(max(last_turn), 0)+1 FROM queue_turns))
                   ON CONFLICT(owner_id) DO UPDATE SET last_turn=excluded.last_turn""", (batch["owner_id"],),
            )
            connection.execute(
                "UPDATE batches SET status='running', updated_at=? WHERE id=?",
                (now, batch["id"]),
            )
            connection.execute(
                """INSERT INTO attempts(batch_id, position, number, started_at)
                   VALUES (?, ?, ?, ?)""",
                (job["batch_id"], job["position"], job["attempts"], now),
            )
            return {
                **dict(job),
                "source_language": batch["source_language"],
                "target_language": batch["target_language"],
                "owner_id": batch["owner_id"],
            }

    def finish(
        self, job: dict, outcome: str, *, message: str | None = None,
        output_path: str | None = None, output_hash: str | None = None,
        retry_delay: float = 0, error_code: str | None = None, evidence: dict | None = None,
    ) -> bool:
        batch_id = job["batch_id"]
        now = time()
        pending = outcome in {"retry", "access", "interface", "storage"}
        details = json.dumps(evidence or {})
        with self._transaction(write=True) as connection:
            cancelled = connection.execute("SELECT cancel_requested FROM batches WHERE id=?", (batch_id,)).fetchone()[0]
            if cancelled and outcome in {"retry", "storage"}:
                pending, outcome = False, "cancelled"
            connection.execute(
                """UPDATE jobs SET status=?, error=?, output_path=?, output_hash=?,
                       retries=retries+?, ready_at=?, error_code=?, evidence=?, reviewed_at=?
                   WHERE batch_id=? AND position=? AND status='running'""",
                ("pending" if pending else outcome, message, output_path, output_hash,
                 int(outcome == "retry"), now + retry_delay, error_code, details,
                 now if outcome == "reused" else None, batch_id, job["position"]),
            )
            connection.execute(
                """UPDATE attempts SET finished_at=?, outcome=?, message=?, error_code=?, evidence=?
                   WHERE batch_id=? AND position=? AND number=?""",
                (now, outcome, message, error_code, details, batch_id, job["position"], job["attempts"]),
            )
            if outcome in {"access", "interface", "storage"}:
                connection.execute(
                    """UPDATE batches SET status='paused', pause_kind=?, pause_reason=?, updated_at=?
                       WHERE id=?""",
                    ("operator" if outcome == "storage" else "provider", message, now, batch_id),
                )
                return False
            return self._refresh_batch(connection, batch_id, now)

    def _refresh_batch(self, connection: sqlite3.Connection, batch_id: str, now: float) -> bool:
        counts = dict(connection.execute(
            "SELECT status, COUNT(*) FROM jobs WHERE batch_id=? GROUP BY status", (batch_id,)
        ))
        if counts.get("pending") or counts.get("running"):
            connection.execute(
                """UPDATE batches SET updated_at=?,
                   status=CASE WHEN status='running' AND ?=0 THEN 'queued' ELSE status END WHERE id=?""",
                (now, counts.get("running", 0), batch_id),
            )
            return False
        cancelled = connection.execute("SELECT cancel_requested FROM batches WHERE id=?", (batch_id,)).fetchone()[0]
        if cancelled:
            status = "cancelled"
        elif counts.get("needs_review"):
            status = "needs_review"
        elif counts.get("failed"):
            status = "completed_with_errors" if counts.get("succeeded") or counts.get("reused") else "failed"
        elif counts.get("succeeded") or counts.get("reused") or counts.get("removed"):
            status = "completed"
        else:
            status = "already_target"
        connection.execute(
            """UPDATE batches SET status=?, pause_kind=NULL, pause_reason=NULL, updated_at=? WHERE id=?""",
            (status, now, batch_id),
        )
        return status != "needs_review"

    def review_job(
        self, batch_id: str, position: int, *, expected: str, outcome: str, note: str,
        output_path: str | None, error_code: str | None,
    ) -> bool:
        now = time()
        with self._transaction(write=True) as connection:
            updated = connection.execute(
                """UPDATE jobs SET status=?, output_path=?, reviewed_at=?, review_note=?,
                       error_code=?, error=? WHERE batch_id=? AND position=? AND status=?""",
                (outcome, output_path, now, note, error_code,
                 note if error_code else None, batch_id, position, expected),
            ).rowcount
            if updated != 1:
                raise ValueError("The image is no longer eligible for this review.")
            return self._refresh_batch(connection, batch_id, now)

    def requeue_missing_candidates(self, batch_id: str, positions: list[int]) -> None:
        with self._transaction(write=True) as connection:
            updated = connection.executemany(
                """UPDATE jobs SET status='pending', output_path=NULL, output_hash=NULL, retries=0,
                   ready_at=0, error=NULL, error_code=NULL, evidence='{}'
                   WHERE batch_id=? AND position=? AND status='needs_review'""",
                [(batch_id, position) for position in positions],
            ).rowcount
            if updated != len(positions):
                raise ValueError("A missing candidate changed status during recovery.")
            connection.execute(
                "UPDATE batches SET status='queued', updated_at=? WHERE id=? AND status='needs_review'",
                (time(), batch_id),
            )

    def set_pause(self, batch_id: str, paused: bool) -> None:
        with self._transaction(write=True) as connection:
            if paused:
                connection.execute(
                    """UPDATE batches SET status='paused', pause_kind='operator',
                           pause_reason='Paused by operator.', updated_at=?
                       WHERE id=? AND status IN ('queued', 'running')""",
                    (time(), batch_id),
                )
            else:
                connection.execute(
                    """UPDATE batches SET status='queued', pause_kind=NULL, pause_reason=NULL,
                           updated_at=? WHERE id=? AND status='paused'""",
                    (time(), batch_id),
                )
                if connection.execute("SELECT cancel_requested FROM batches WHERE id=?", (batch_id,)).fetchone()[0]:
                    connection.execute("UPDATE jobs SET status='cancelled' WHERE batch_id=? AND status='pending'", (batch_id,))
                    self._refresh_batch(connection, batch_id, time())

    def cancel_batch(self, batch_id: str) -> None:
        with self._transaction(write=True) as connection:
            batch = connection.execute("SELECT status, pause_kind FROM batches WHERE id=?", (batch_id,)).fetchone()
            if batch["pause_kind"] == "provider" or batch["status"] not in {"queued", "running", "paused"}:
                raise ValueError("Only queued, running, or operator-paused batches can be cancelled.")
            connection.execute("UPDATE batches SET cancel_requested=1 WHERE id=?", (batch_id,))
            connection.execute("UPDATE jobs SET status='cancelled' WHERE batch_id=? AND status='pending'", (batch_id,))
            self._refresh_batch(connection, batch_id, time())

    def retry_batch(self, batch_id: str, positions: list[int]) -> None:
        with self._transaction(write=True) as connection:
            batch = connection.execute("SELECT status, artifacts_expired_at FROM batches WHERE id=?", (batch_id,)).fetchone()
            if batch["status"] not in {"failed", "needs_review", "completed_with_errors", "cancelled"} or batch["artifacts_expired_at"]:
                raise ValueError("This batch cannot be retried.")
            updated = connection.executemany(
                """UPDATE jobs SET status='pending', retries=0, ready_at=0, error=NULL, error_code=NULL,
                   output_path=NULL, output_hash=NULL, evidence='{}', reviewed_at=NULL, review_note=NULL
                   WHERE batch_id=? AND position=? AND status IN ('failed','cancelled')""",
                [(batch_id, position) for position in positions],
            ).rowcount
            if updated != len(positions):
                raise ValueError("A retryable image changed status. Refresh the batch.")
            connection.execute(
                "UPDATE batches SET status='queued', cancel_requested=0, pause_kind=NULL, pause_reason=NULL, updated_at=? WHERE id=?",
                (time(), batch_id),
            )

    def set_priority(self, batch_id: str, priority: int) -> bool:
        with self._transaction(write=True) as connection:
            return connection.execute(
                "UPDATE batches SET priority=? WHERE id=? AND owner_id<>'' AND cancel_requested=0 AND status IN ('queued','running','paused')",
                (priority, batch_id),
            ).rowcount == 1

    def expire_artifacts(self, cutoff: float) -> list[dict]:
        with self._transaction(write=True) as connection:
            connection.execute(
                """UPDATE batches SET artifacts_expired_at=? WHERE owner_id<>'' AND artifacts_expired_at IS NULL
                   AND updated_at<? AND status IN ('failed','needs_review','completed_with_errors','completed','already_target','cancelled')""",
                (time(), cutoff),
            )
            return [dict(row) for row in connection.execute(
                "SELECT id, owner_id FROM batches WHERE artifacts_expired_at IS NOT NULL AND artifacts_cleaned=0 LIMIT 100"
            )]

    def mark_cleaned(self, batch_id: str) -> None:
        with self._transaction(write=True) as connection:
            connection.execute("UPDATE batches SET artifacts_cleaned=1 WHERE id=?", (batch_id,))

    def retained_inputs(self, owner: str) -> set[str]:
        with self._transaction() as connection:
            return {row[0].casefold() for row in connection.execute(
                """SELECT j.filename FROM jobs j JOIN batches b ON b.id=j.batch_id
                   WHERE b.owner_id=? AND b.artifacts_expired_at IS NULL""", (owner,),
            )}

    @staticmethod
    def _provider_pause(connection: sqlite3.Connection) -> sqlite3.Row | None:
        return connection.execute(
            """SELECT id, owner_id, pause_reason FROM batches
               WHERE status='paused' AND pause_kind='provider' ORDER BY updated_at LIMIT 1"""
        ).fetchone()

    def _batch_state(self, connection: sqlite3.Connection, batch_id: str, admin: str) -> dict | None:
        batch = connection.execute(
            """SELECT id, source_language, target_language, status, pause_kind, pause_reason, created_at, updated_at, owner_id,
                      priority, cancel_requested, artifacts_expired_at FROM batches WHERE id=?""",
            (batch_id,),
        ).fetchone()
        if batch is None:
            return None
        provider_pause = self._provider_pause(connection)
        pause = None
        if provider_pause is not None:
            if provider_pause["owner_id"] == batch["owner_id"]:
                pause = {"id": provider_pause["id"], "pause_reason": provider_pause["pause_reason"]}
            else:
                pause = {"pause_reason": "Translation processing is paused by the provider."}
        queue = (self._queue_states(connection, admin, provider_pause is not None).get(batch_id)
                 if batch["status"] in {"queued", "running", "paused"} else None)
        pace = []
        if queue and not pause and batch["status"] in {"queued", "running"}:
            recent = connection.execute(
                """SELECT started_at, finished_at FROM attempts WHERE batch_id=?
                   AND finished_at > started_at AND outcome IN ('needs_review','succeeded','reused','already_target')
                   ORDER BY finished_at DESC LIMIT 10""", (batch_id,),
            ).fetchall()
            # Intervals between completions include time spent waiting for other workspaces.
            for current, previous in zip(recent, recent[1:]):
                pace.append(current["finished_at"] - previous["finished_at"])
            if recent and not pace:
                pace.append(recent[0]["finished_at"] - recent[0]["started_at"])
        return {**dict(batch), "provider_pause": pause, "queue": queue, "recent_pace": sorted(pace)}

    def progress(self, batch_id: str, admin: str = "") -> dict | None:
        with self._transaction() as connection:
            batch = self._batch_state(connection, batch_id, admin)
            if batch is not None:
                batch["counts"] = dict(connection.execute(
                    "SELECT status, COUNT(*) FROM jobs WHERE batch_id=? GROUP BY status", (batch_id,),
                ))
            return batch

    def snapshot(self, batch_id: str, admin: str = "") -> dict | None:
        with self._transaction() as connection:
            batch = self._batch_state(connection, batch_id, admin)
            if batch is None:
                return None
            jobs = [dict(row) for row in connection.execute(
                """SELECT position, filename, status, attempts, error, error_code, output_path,
                          source_hash AS original_sha256, output_hash AS output_sha256,
                          evidence, reviewed_at, review_note
                   FROM jobs WHERE batch_id=? ORDER BY position""",
                (batch_id,),
            )]
            history = {job["position"]: [] for job in jobs}
            for attempt in connection.execute(
                """SELECT position, number, started_at, finished_at, outcome, message,
                          error_code, evidence FROM attempts
                   WHERE batch_id=? ORDER BY position, number""",
                (batch_id,),
            ):
                attempt_data = dict(attempt)
                attempt_data["evidence"] = json.loads(attempt_data["evidence"])
                history[attempt_data.pop("position")].append(attempt_data)
            for job in jobs:
                job["evidence"] = json.loads(job["evidence"])
                job["history"] = history[job["position"]]
                job["processing_seconds"] = sum(
                    entry["finished_at"] - entry["started_at"] for entry in job["history"]
                    if entry["finished_at"] is not None
                )
            return {**batch, "images": jobs}

    def submitted_images(self, hashes: list[str], source: str, target: str, owner: str) -> dict[str, str]:
        placeholders = ",".join("?" for _ in hashes)
        with self._transaction() as connection:
            rows = connection.execute(
                f"""SELECT j.source_hash, b.id FROM jobs j JOIN batches b ON b.id=j.batch_id
                    WHERE j.source_hash IN ({placeholders}) AND b.owner_id=?
                    AND b.source_language=? COLLATE NOCASE AND b.target_language=? COLLATE NOCASE
                    AND b.artifacts_expired_at IS NULL AND j.status NOT IN ('failed','removed','cancelled')
                    ORDER BY b.created_at""",
                (*hashes, owner, source, target),
            )
            return dict(rows)

    def cached_output(self, source_hash: str, target: str, source: str = "auto", owner: str = "") -> sqlite3.Row | None:
        with self._transaction() as connection:
            return connection.execute(
                """SELECT j.output_path, j.output_hash, j.status, j.evidence
                   FROM jobs j JOIN batches b ON b.id=j.batch_id
                   WHERE j.source_hash=? AND b.target_language=? COLLATE NOCASE
                     AND b.source_language=? COLLATE NOCASE AND b.owner_id=? AND b.artifacts_expired_at IS NULL
                     AND j.output_hash <> j.source_hash
                     AND (j.status='needs_review'
                          OR (j.status IN ('succeeded', 'reused') AND j.reviewed_at IS NOT NULL))
                   ORDER BY (j.status='needs_review'), b.created_at DESC, j.position DESC LIMIT 1""",
                (source_hash, target, source, owner),
            ).fetchone()

    def review_inbox(self, owner: str, cursor: str | None = None, limit: int = 25) -> dict:
        batch_id, position = cursor.split(":") if cursor else ("", "0")
        with self._transaction() as connection:
            rows = [dict(row) for row in connection.execute(
                """SELECT j.batch_id, j.position, j.filename, b.source_language, b.target_language
                   FROM jobs j JOIN batches b ON b.id=j.batch_id WHERE b.owner_id=?
                   AND b.artifacts_expired_at IS NULL AND j.status='needs_review'
                   AND (j.batch_id, j.position) > (?, ?) ORDER BY j.batch_id, j.position LIMIT ?""",
                (owner, batch_id, int(position), limit + 1))]
        page = rows[:limit]
        return {"items": page, "next": f"{page[-1]['batch_id']}:{page[-1]['position']}" if len(rows) > limit else None}

    def monthly_usage(self, owner: str) -> dict:
        start = month_start()
        with self._transaction() as connection:
            counts = dict(connection.execute(
                """SELECT j.status, count(*) FROM jobs j JOIN batches b ON j.batch_id=b.id
                   WHERE b.owner_id=? AND b.created_at>=? GROUP BY j.status""", (owner, start)))
        approved = counts.get("succeeded", 0) + counts.get("reused", 0)
        return {"month": datetime.fromtimestamp(start, UTC).strftime("%Y-%m"), "submitted": sum(counts.values()),
                "approved": approved, "translated": approved + counts.get("needs_review", 0),
                "failed": counts.get("failed", 0)}

    def presets(self, owner: str) -> list[dict]:
        with self._transaction() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT source, target FROM language_presets WHERE owner_id=? ORDER BY source, target", (owner,))]

    def update_preset(self, owner: str, source: str, target: str, remove: bool) -> None:
        with self._transaction(write=True) as connection:
            sql = ("DELETE FROM language_presets WHERE owner_id=? AND source=? AND target=?" if remove else
                   "INSERT OR IGNORE INTO language_presets(owner_id, source, target) VALUES (?, ?, ?)")
            connection.execute(sql, (owner, source, target))

    def list_batches(self, limit: int, before: str | None = None, owner: str = "", query: str = "") -> list[dict]:
        with self._transaction() as connection:
            connection.create_function("casefold", 1, str.casefold, deterministic=True)
            return [dict(row) for row in connection.execute(
                """WITH cutoff AS (SELECT created_at FROM batches WHERE id = :before AND owner_id = :owner)
                   SELECT b.id, b.source_language, b.target_language, b.status,
                          b.pause_reason, b.created_at, b.updated_at,
                          (SELECT COUNT(*) FROM jobs WHERE batch_id = b.id) AS total,
                          (SELECT filename FROM jobs WHERE batch_id = b.id
                           AND (:query = '' OR instr(casefold(filename), :query) > 0)
                           ORDER BY position LIMIT 1) AS first_filename
                   FROM batches b LEFT JOIN cutoff ON 1 = 1
                   WHERE b.owner_id = :owner AND (:before IS NULL OR b.created_at < cutoff.created_at
                      OR (b.created_at = cutoff.created_at AND b.id > :before))
                   AND (:query = '' OR first_filename IS NOT NULL)
                   ORDER BY b.created_at DESC, b.id LIMIT :limit""",
                {"limit": limit, "before": before, "owner": owner, "query": query.strip().casefold()},
            )]
