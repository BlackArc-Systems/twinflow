"""A small durable local repository; transport and engine have no SQL dependencies."""

from __future__ import annotations

import builtins
import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar, cast

_T = TypeVar("_T")

# Fixed literals only; never caller input (they are interpolated into ALTER TABLE).
_TOOL_AUDIT_COLUMNS = (
    ("caller_id", "TEXT"),
    ("tool", "TEXT"),
    ("request_key", "TEXT"),
    ("input_digest", "TEXT"),
    ("duration_ms", "REAL"),
)
_AUDIT_FIELDS = (
    "occurred_at",
    "operation",
    "object_kind",
    "object_id",
    "outcome",
    "correlation_id",
    *(column for column, _ in _TOOL_AUDIT_COLUMNS),
)
_JOB_SUMMARY_BODY = """
json_set(json_remove(body, '$.result'), '$.result', json_object(
    'headline', json_extract(body, '$.result.headline'),
    'level', json_extract(body, '$.result.level'),
    'config_version', json_extract(body, '$.result.config_version'),
    'verdict', json_object('sentence', json_extract(body, '$.result.verdict.sentence')),
    'forecast', json_object('headline', json_extract(body, '$.result.forecast.headline'))
))
"""


class WorkspaceRepository:
    """Store JSON records and atomic job idempotency claims in one local workspace.

    One workspace belongs to one trusted local operator. Remote tenant isolation is
    the responsibility of a separately configured deployment boundary.
    """

    def __init__(self, root: str | Path, *, max_records_per_kind: int = 10_000) -> None:
        self.max_records_per_kind = max_records_per_kind
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "workspace.sqlite3"
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                "kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, "
                "created INTEGER PRIMARY KEY AUTOINCREMENT, UNIQUE(kind,id))"
            )
            db.execute("CREATE INDEX IF NOT EXISTS records_kind_created ON records(kind, created)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS records_kind_project_created "
                "ON records(kind, json_extract(body,'$.project_id'), created)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests ("
                "key TEXT PRIMARY KEY, digest TEXT NOT NULL, job_id TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS audit_events ("
                "sequence INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at TEXT NOT NULL, "
                "operation TEXT NOT NULL, object_kind TEXT NOT NULL, object_id TEXT NOT NULL, "
                "outcome TEXT NOT NULL, correlation_id TEXT)"
            )
        self._migrate_audit_events()

    def _migrate_audit_events(self) -> None:
        """Forward-only: add the tool-audit columns (COMP-122) to any audit table.

        Fresh and existing workspaces take the same path. The write lock is held while
        the columns are read, so two processes opening one workspace cannot both add one.
        """
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            present = {row[1] for row in db.execute("PRAGMA table_info(audit_events)")}
            for column, column_type in _TOOL_AUDIT_COLUMNS:
                if column not in present:
                    db.execute(f"ALTER TABLE audit_events ADD COLUMN {column} {column_type}")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, kind: str, record_id: str, payload: dict[str, Any]) -> None:
        """Insert an immutable identity, refusing replacement."""
        try:
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()
                if count is not None and count[0] >= self.max_records_per_kind:
                    raise ValueError("Workspace record quota reached")
                db.execute(
                    "INSERT INTO records(kind,id,body) VALUES(?,?,?)",
                    (kind, record_id, json.dumps(payload, allow_nan=False)),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Record already exists") from exc

    def get(self, kind: str, record_id: str) -> dict[str, Any]:
        """Get one scoped record; returned JSON is detached from storage."""
        with self._connection() as db:
            row = db.execute(
                "SELECT body FROM records WHERE kind=? AND id=?", (kind, record_id)
            ).fetchone()
        if row is None:
            raise KeyError(record_id)
        return cast(dict[str, Any], json.loads(row[0]))

    def publish_once(self, kind: str, record_id: str, payload: dict[str, Any]) -> None:
        """Publish content-addressed evidence. An identical concurrent publish is safe."""
        try:
            existing = self.get(kind, record_id)
        except KeyError:
            try:
                self.create(kind, record_id, payload)
                return
            except ValueError as exc:
                try:
                    existing = self.get(kind, record_id)
                except KeyError:
                    raise exc from None
        if existing != payload:
            raise ValueError("An immutable record already exists with different content")

    def publish_artifact(
        self,
        kind: str,
        pointer_kind: str,
        build: Callable[[int], tuple[str, dict[str, Any], dict[str, Any], _T]],
    ) -> _T:
        """Allocate, append, and activate one artifact under a single write transaction."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()[0]
            if count >= self.max_records_per_kind:
                raise ValueError("Workspace record quota reached")
            pointers, exists = db.execute(
                "SELECT COUNT(*), COUNT(CASE WHEN id = ? THEN 1 END) FROM records WHERE kind=?",
                (kind, pointer_kind),
            ).fetchone()
            if not exists and pointers >= self.max_records_per_kind:
                raise ValueError("Workspace record quota reached")
            record_id, record, pointer, result = build(count + 1)
            db.execute(
                "INSERT INTO records(kind,id,body) VALUES(?,?,?)",
                (kind, record_id, json.dumps(record, allow_nan=False)),
            )
            db.execute(
                "INSERT INTO records(kind,id,body) VALUES(?,?,?) "
                "ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body",
                (pointer_kind, kind, json.dumps(pointer, allow_nan=False)),
            )
            return result

    def active_artifact(
        self,
        kind: str,
        pointer_kind: str,
        record_id: Callable[[int], str],
    ) -> tuple[int, dict[str, Any] | None, dict[str, Any] | None]:
        """Read the pointer and expected newest record from one SQLite snapshot."""
        with self._connection() as db:
            db.execute("BEGIN")
            count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()[0]
            pointer = db.execute(
                "SELECT body FROM records WHERE kind=? AND id=?", (pointer_kind, kind)
            ).fetchone()
            record = db.execute(
                "SELECT body FROM records WHERE kind=? AND id=?", (kind, record_id(count))
            ).fetchone()
        return (
            count,
            json.loads(pointer[0]) if pointer is not None else None,
            json.loads(record[0]) if record is not None else None,
        )

    def list(self, kind: str, limit: int = 100) -> list[dict[str, Any]]:
        """Newest first, with an explicit result bound."""
        with self._connection() as db:
            rows = db.execute(
                "SELECT body FROM records WHERE kind=? ORDER BY created DESC LIMIT ?",
                (kind, max(1, min(limit, 1000))),
            ).fetchall()
        return [cast(dict[str, Any], json.loads(row[0])) for row in rows]

    def check_readable(self) -> None:
        """Probe the workspace schema without loading an artifact or full job record."""
        with self._connection() as db:
            db.execute("SELECT id FROM records LIMIT 1").fetchone()

    def job_counts(self) -> dict[str, int]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT json_extract(body, '$.status') AS status, COUNT(*) "
                "FROM records WHERE kind='jobs' GROUP BY status"
            ).fetchall()
        return {str(status): int(count) for status, count in rows}

    def page(
        self,
        kind: str,
        *,
        filters: Sequence[tuple[Sequence[str], str | None, str]] = (),
        created_since: str | None = None,
        before: int | None = None,
        limit: int = 100,
        job_summary: bool = False,
        job_project: str | None = None,
        job_projects: Sequence[str] | None = None,
        job_role: str | None = None,
    ) -> tuple[builtins.list[dict[str, Any]], int | None]:
        """Newest first, filtered, and paged by insertion order.

        Each filter is `(json paths, default, value)`: the first path present in the body
        (else `default`) must equal `value`. `created_since` bounds `$.created_at` from
        below. `before` is the cursor a previous page returned. Returns the rows and the
        cursor of the next page, or None on the last page.
        """
        clauses = ["kind=?"]
        parameters: builtins.list[Any] = [kind]
        if before is not None:
            clauses.append("created<?")
            parameters.append(before)
        if created_since is not None:
            clauses.append("json_extract(body,'$.created_at')>=?")
            parameters.append(created_since)
        for paths, default, value in filters:
            terms = ",".join(["json_extract(body,?)"] * len(paths) + ["?"])
            clauses.append(f"coalesce({terms})=?")
            parameters += [*paths, default, value]
        if job_project is not None:
            clauses.append("json_extract(body,'$.project_id') = ?")
            parameters.append(job_project)
        if job_projects is not None:
            clauses.append("json_extract(body,'$.project_id') IN (SELECT value FROM json_each(?))")
            parameters.append(json.dumps(list(job_projects)))
        if job_role is not None:
            clauses.append(
                "json_extract(body,'$.domain')='process' "
                "AND json_extract(body,'$.result.scenarios[0].status')='ok' "
                "AND EXISTS (SELECT 1 FROM json_each(body,'$.result.scenarios[0].resources') r "
                "WHERE r.type='object' AND json_extract(r.value,'$.kind') IN ('staff','part_time') "
                "AND tf_role_label(json_extract(r.value,'$.label'))=?)"
            )
            parameters.append(job_role)
        bounded = max(1, min(limit, 1000))
        body = _JOB_SUMMARY_BODY if kind == "jobs" and job_summary else "body"
        with self._connection() as db:
            if job_role is not None:
                db.create_function(
                    "tf_role_label",
                    1,
                    lambda label: f"role:{label.lower()}" if isinstance(label, str) else None,
                    deterministic=True,
                )
            rows = db.execute(
                f"SELECT created,{body} FROM records WHERE "  # noqa: S608 - fixed fragments only
                + " AND ".join(clauses)
                + " ORDER BY created DESC LIMIT ?",
                (*parameters, bounded + 1),
            ).fetchall()
        more = len(rows) > bounded
        rows = rows[:bounded]
        cursor = int(rows[-1][0]) if more else None
        return [cast(dict[str, Any], json.loads(row[1])) for row in rows], cursor

    def count(self, kind: str) -> int:
        """Count records of one fixed application kind."""
        with self._connection() as db:
            row = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()
        return int(row[0]) if row is not None else 0

    def update(self, kind: str, record_id: str, payload: dict[str, Any]) -> None:
        """Replace mutable job/draft state; scenario callers use create only."""
        if kind == "scenarios":
            raise ValueError("Scenario versions are immutable")
        with self._connection() as db:
            result = db.execute(
                "UPDATE records SET body=? WHERE kind=? AND id=?",
                (json.dumps(payload, allow_nan=False), kind, record_id),
            )
            if result.rowcount != 1:
                raise KeyError(record_id)

    def remove_operation_view(self, view_id: str, caller_id: str) -> bool:
        """Only the authenticated owner can remove a saved Operations filter."""
        with self._connection() as db:
            result = db.execute(
                "DELETE FROM records WHERE kind='operation_views' AND id=? "
                "AND json_extract(body,'$.caller_id')=?",
                (view_id, caller_id),
            )
            return result.rowcount == 1

    def claim_job(
        self, key: str, digest: str, job: dict[str, Any], max_active_jobs: int = 4
    ) -> tuple[str, bool]:
        """Atomically replay a claim or admit a new job under the durable queue bound."""
        return self.claim_jobs([(key, digest, job)], max_active_jobs)[0]

    def claim_jobs(
        self, claims: Sequence[tuple[str, str, dict[str, Any]]], max_active_jobs: int
    ) -> builtins.list[tuple[str, bool]]:
        """Admit all new members in one transaction, or leave every claim unchanged."""
        if len({key for key, _, _ in claims}) != len(claims):
            raise ValueError("A job group cannot repeat a request key")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            outcomes: builtins.list[tuple[str, bool]] = []
            pending = []
            for key, digest, job in claims:
                row = db.execute(
                    "SELECT digest,job_id FROM requests WHERE key=?", (key,)
                ).fetchone()
                if row is None:
                    pending.append((key, digest, job))
                    outcomes.append((str(job["id"]), True))
                else:
                    if row[0] != digest:
                        raise ValueError("Request key was used with different inputs")
                    outcomes.append((str(row[1]), False))
            if not pending:
                return outcomes
            total = db.execute("SELECT COUNT(*) FROM records WHERE kind='jobs'").fetchone()
            if total is not None and total[0] + len(pending) > self.max_records_per_kind:
                raise ValueError("Workspace record quota reached")
            active = db.execute(
                "SELECT COUNT(*) FROM records WHERE kind='jobs' "
                "AND json_extract(body, '$.status') IN ('queued','running','cancel_requested')"
            ).fetchone()
            if len(pending) > max_active_jobs:
                raise ValueError(
                    f"This workspace can admit at most {max_active_jobs} jobs per group"
                )
            if active is not None and int(active[0]) + len(pending) > max_active_jobs:
                raise ValueError("Workspace compute queue is full; wait for an existing job")
            for key, digest, job in pending:
                job_id = str(job["id"])
                db.execute(
                    "INSERT INTO records(kind,id,body) VALUES(?,?,?)",
                    ("jobs", job_id, json.dumps(job, allow_nan=False)),
                )
                db.execute(
                    "INSERT INTO requests(key,digest,job_id) VALUES(?,?,?)", (key, digest, job_id)
                )
        return outcomes

    def find_request_claim(self, key: str) -> tuple[str, str] | None:
        """The `(input digest, result id)` claimed under `key`, or None when unclaimed."""
        with self._connection() as db:
            row = db.execute("SELECT digest,job_id FROM requests WHERE key=?", (key,)).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def claim_request(
        self,
        key: str,
        digest: str,
        result_id: str,
        records: Sequence[tuple[str, str, dict[str, Any]]],
    ) -> tuple[str, str]:
        """Atomically store `records` and claim `key` for `result_id`, or keep the first claim.

        Returns the `(digest, result id)` that owns `key` after the call. When `key` was
        already claimed nothing is written and the existing claim is returned, so a caller
        that lost a race can compare digests and replay the winner's result. Unlike
        `claim_job`, the claimed result may live in any record kind, and no job is created.
        """
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT digest,job_id FROM requests WHERE key=?", (key,)).fetchone()
            if row:
                return str(row[0]), str(row[1])
            for kind, record_id, payload in records:
                self._insert_within_quota(db, kind, record_id, payload)
            db.execute(
                "INSERT INTO requests(key,digest,job_id) VALUES(?,?,?)", (key, digest, result_id)
            )
        return digest, result_id

    def _insert_within_quota(
        self, db: sqlite3.Connection, kind: str, record_id: str, payload: dict[str, Any]
    ) -> None:
        count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()
        if count is not None and count[0] >= self.max_records_per_kind:
            raise ValueError("Workspace record quota reached")
        try:
            db.execute(
                "INSERT INTO records(kind,id,body) VALUES(?,?,?)",
                (kind, record_id, json.dumps(payload, allow_nan=False)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Record already exists") from exc

    def transition_job(
        self,
        job_id: str,
        expected_statuses: tuple[str, ...],
        changes: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Compare-and-set a job while holding the SQLite write lock."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body FROM records WHERE kind='jobs' AND id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            job = cast(dict[str, Any], json.loads(row[0]))
            if str(job.get("status")) not in expected_statuses:
                return None
            job.update(changes)
            db.execute(
                "UPDATE records SET body=? WHERE kind='jobs' AND id=?",
                (json.dumps(job, allow_nan=False), job_id),
            )
            return job

    def recover_jobs(self, finished_at: str) -> int:
        """Resolve every nonterminal job left by the previous owner in one transaction."""
        with self._connection() as db:
            recovered = db.execute(
                """
                UPDATE records SET body=json_set(
                    body,
                    '$.status', CASE json_extract(body, '$.status')
                        WHEN 'cancel_requested' THEN 'canceled' ELSE 'interrupted' END,
                    '$.error', CASE json_extract(body, '$.status')
                        WHEN 'cancel_requested' THEN NULL ELSE ? END,
                    '$.finished_at', ?
                )
                WHERE kind='jobs'
                  AND json_extract(body, '$.status') IN ('queued','running','cancel_requested')
                """,
                ("Service restarted before result publication", finished_at),
            )
            return recovered.rowcount

    def append_audit(
        self,
        occurred_at: str,
        operation: str,
        object_kind: str,
        object_id: str,
        outcome: str,
        correlation_id: str | None = None,
        *,
        caller_id: str | None = None,
    ) -> None:
        """Append one bounded service operation record."""
        with self._connection() as db:
            db.execute(
                "INSERT INTO audit_events"
                "(occurred_at,operation,object_kind,object_id,outcome,correlation_id,caller_id) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    occurred_at,
                    operation[:80],
                    object_kind[:80],
                    object_id[:256],
                    outcome[:80],
                    correlation_id,
                    caller_id,
                ),
            )

    def append_tool_audit(
        self,
        *,
        occurred_at: str,
        caller_id: str,
        tool: str,
        request_key: str | None,
        input_digest: str,
        outcome: str,
        duration_ms: float,
        correlation_id: str | None,
    ) -> None:
        """Append one tool-call audit row (operation ``tool_call``, object = the tool)."""
        with self._connection() as db:
            db.execute(
                "INSERT INTO audit_events"
                "(occurred_at,operation,object_kind,object_id,outcome,correlation_id,"
                "caller_id,tool,request_key,input_digest,duration_ms) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    occurred_at,
                    "tool_call",
                    "tool",
                    tool[:256],
                    outcome[:80],
                    correlation_id,
                    caller_id,
                    tool,
                    request_key,
                    input_digest,
                    duration_ms,
                ),
            )

    def audit_events(self, limit: int = 100) -> builtins.list[dict[str, object]]:
        """Return recent audit metadata without exposing arbitrary SQL.

        Rows written before the tool-audit migration carry None in its columns.
        """
        with self._connection() as db:
            rows = db.execute(
                f"SELECT {','.join(_AUDIT_FIELDS)} "  # noqa: S608 - fixed column literals
                "FROM audit_events ORDER BY sequence DESC LIMIT ?",
                (max(1, min(limit, 1000)),),
            ).fetchall()
        return [dict(zip(_AUDIT_FIELDS, row, strict=True)) for row in rows]

    def backup_to(self, destination: str | Path) -> None:
        """Create a transactionally consistent SQLite copy using the backup API."""
        target = Path(destination)
        with self._connection() as source, sqlite3.connect(target) as backup:
            source.backup(backup)
