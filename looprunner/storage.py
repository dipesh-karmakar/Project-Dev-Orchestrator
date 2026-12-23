# @file      storage.py
# @brief     Persists LoopRunner runs and configuration.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Stores run state, logs, settings, and manual Jenkins builds in SQLite.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner storage component."""

from __future__ import annotations

from typing import Any
from pathlib import Path
from contextlib import closing
from datetime import datetime
import os
import sqlite3
from datetime import timezone
import uuid
from .common import (
    AGENTS,
    AppError,
    MAX_LOG_CHARS,
    MAX_REVISION_CONTEXT_CHARS,
    MAX_REVISION_FEEDBACK_CHARS,
    issue_test_marker,
)


class RunStore:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._initialize()
        try:
            os.chmod(self.database_path, 0o600)
        except OSError as exc:
            raise AppError("Could not secure the run-log database permissions.", 500) from exc

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    issue_key TEXT NOT NULL,
                    issue_summary TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    status TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    worktree TEXT NOT NULL DEFAULT '',
                    source_repo_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    exit_code INTEGER,
                    test_filter TEXT NOT NULL DEFAULT '',
                    revision_feedback TEXT NOT NULL DEFAULT '',
                    revision_count INTEGER NOT NULL DEFAULT 0,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    include_attachments INTEGER NOT NULL DEFAULT 0,
                    jira_base_url TEXT NOT NULL DEFAULT '',
                    jira_uploaded_revision INTEGER NOT NULL DEFAULT -1,
                    jira_upload_format_version INTEGER NOT NULL DEFAULT 0,
                    github_commit_sha TEXT NOT NULL DEFAULT '',
                    github_pr_url TEXT NOT NULL DEFAULT '',
                    jenkins_queue_url TEXT NOT NULL DEFAULT '',
                    jenkins_build_url TEXT NOT NULL DEFAULT '',
                    jenkins_build_number INTEGER,
                    jenkins_status TEXT NOT NULL DEFAULT 'not_started',
                    jenkins_result TEXT NOT NULL DEFAULT '',
                    jenkins_commit_sha TEXT NOT NULL DEFAULT '',
                    jenkins_actual_commit_sha TEXT NOT NULL DEFAULT '',
                    github_published_revision INTEGER NOT NULL DEFAULT -1,
                    log TEXT NOT NULL DEFAULT ''
                )
                """
            )
            run_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(runs)")
            }
            if "test_filter" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN test_filter TEXT NOT NULL DEFAULT ''"
                )
            if "revision_feedback" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN revision_feedback TEXT NOT NULL DEFAULT ''"
                )
            if "revision_count" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN revision_count INTEGER NOT NULL DEFAULT 0"
                )
            if "review_status" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'"
                )
            if "include_attachments" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN include_attachments INTEGER NOT NULL DEFAULT 0"
                )
            if "jira_base_url" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN jira_base_url TEXT NOT NULL DEFAULT ''"
                )
            if "jira_uploaded_revision" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN jira_uploaded_revision INTEGER NOT NULL DEFAULT -1"
                )
            if "jira_upload_format_version" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN jira_upload_format_version INTEGER NOT NULL DEFAULT 0"
                )
            if "source_repo_path" not in run_columns:
                connection.execute(
                    "ALTER TABLE runs ADD COLUMN source_repo_path TEXT NOT NULL DEFAULT ''"
                )
            integration_columns = {
                "github_commit_sha": "TEXT NOT NULL DEFAULT ''",
                "github_pr_url": "TEXT NOT NULL DEFAULT ''",
                "jenkins_queue_url": "TEXT NOT NULL DEFAULT ''",
                "jenkins_build_url": "TEXT NOT NULL DEFAULT ''",
                "jenkins_build_number": "INTEGER",
                "jenkins_status": "TEXT NOT NULL DEFAULT 'not_started'",
                "jenkins_result": "TEXT NOT NULL DEFAULT ''",
                "jenkins_commit_sha": "TEXT NOT NULL DEFAULT ''",
                "jenkins_actual_commit_sha": "TEXT NOT NULL DEFAULT ''",
                "github_published_revision": "INTEGER NOT NULL DEFAULT -1",
            }
            for name, declaration in integration_columns.items():
                if name not in run_columns:
                    connection.execute(f"ALTER TABLE runs ADD COLUMN {name} {declaration}")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS runs_issue_created ON runs(issue_key, created_at DESC)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS manual_jenkins_builds (
                    id TEXT PRIMARY KEY,
                    target TEXT NOT NULL,
                    branch TEXT NOT NULL DEFAULT '',
                    queue_url TEXT NOT NULL,
                    build_url TEXT NOT NULL DEFAULT '',
                    build_number INTEGER,
                    status TEXT NOT NULL,
                    result TEXT NOT NULL DEFAULT '',
                    actual_commit_sha TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS manual_jenkins_created "
                "ON manual_jenkins_builds(created_at DESC)"
            )

    @staticmethod
    def _serialize(row: sqlite3.Row) -> dict[str, Any]:
        return dict(row)

    def create_run(
        self,
        issue_key: str,
        summary: str,
        agent: str,
        include_attachments: bool = False,
        jira_base_url: str = "",
        source_repo_path: str = "",
    ) -> dict[str, Any]:
        if not isinstance(include_attachments, bool):
            raise AppError("Attachment sharing selection must be a boolean.")
        if not isinstance(jira_base_url, str):
            raise AppError("Jira site URL must be text.")
        if not isinstance(source_repo_path, str):
            raise AppError("Local Git repository path must be text.")
        run_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        branch = f"fix/{issue_key}-agent-{run_id[:8]}"
        with closing(self._connect()) as connection, connection:
            active = connection.execute(
                "SELECT id FROM runs WHERE issue_key = ? "
                "AND status IN ('awaiting_approval', 'running') LIMIT 1",
                (issue_key,),
            ).fetchone()
            if active:
                raise AppError(f"{issue_key} already has an active run.", 409)
            connection.execute(
                """
                INSERT INTO runs
                    (id, issue_key, issue_summary, agent, status, branch, test_filter,
                     include_attachments, jira_base_url, source_repo_path, created_at,
                     updated_at, log)
                VALUES (?, ?, ?, ?, 'awaiting_approval', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    issue_key,
                    summary[:500],
                    agent,
                    branch,
                    f"*{issue_test_marker(issue_key)}*",
                    int(include_attachments),
                    jira_base_url,
                    source_repo_path,
                    now,
                    now,
                    (
                        f"Assigned to {AGENTS[agent]}. Waiting for your approval to start.\n"
                        + (
                            "All Jira attachments will be shared with Copilot after approval.\n"
                            if include_attachments
                            else "Jira attachments will not be shared with Copilot.\n"
                        )
                    ),
                ),
            )
        run = self.get_run(run_id)
        if run is None:
            raise AppError("Could not load the newly created run.", 500)
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._serialize(row) if row else None

    def list_issue_runs(self, issue_key: str, exclude_run_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE issue_key = ? AND id != ? "
                "ORDER BY created_at DESC",
                (issue_key, exclude_run_id),
            ).fetchall()
        return [self._serialize(row) for row in rows]

    def update_run_branch(self, run_id: str, branch: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "UPDATE runs SET branch = ?, updated_at = ? WHERE id = ?",
                (branch, now, run_id),
            )
            if cursor.rowcount != 1:
                raise AppError("Run not found while updating its archived branch.", 404)

    def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, issue_key, issue_summary, agent, status, branch, worktree,
                       created_at, updated_at, exit_code, review_status, include_attachments,
                       revision_count, jira_base_url, source_repo_path, jira_uploaded_revision,
                       jira_upload_format_version, github_commit_sha, github_pr_url,
                       jenkins_queue_url, jenkins_build_url, jenkins_build_number,
                       jenkins_status, jenkins_result, jenkins_commit_sha,
                       jenkins_actual_commit_sha, github_published_revision
                FROM runs ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._serialize(row) for row in rows]

    def set_github_publication(
        self,
        run_id: str,
        commit_sha: str,
        pr_url: str,
        revision_count: int,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET github_commit_sha = ?,
                    github_pr_url = CASE WHEN ? = '' THEN github_pr_url ELSE ? END,
                    github_published_revision = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (commit_sha, pr_url, pr_url, revision_count, now, run_id),
            )
            if cursor.rowcount != 1:
                raise AppError("Run not found while saving GitHub publication.", 404)
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise AppError("Could not load the GitHub publication state.", 500)
        return self._serialize(row)

    def set_github_commit_sha(self, run_id: str, commit_sha: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET github_commit_sha = ?,
                    jenkins_queue_url = CASE WHEN github_commit_sha != ? THEN '' ELSE jenkins_queue_url END,
                    jenkins_build_url = CASE WHEN github_commit_sha != ? THEN '' ELSE jenkins_build_url END,
                    jenkins_build_number = CASE WHEN github_commit_sha != ? THEN NULL ELSE jenkins_build_number END,
                    jenkins_status = CASE WHEN github_commit_sha != ? THEN 'not_started' ELSE jenkins_status END,
                    jenkins_result = CASE WHEN github_commit_sha != ? THEN '' ELSE jenkins_result END,
                    jenkins_commit_sha = CASE WHEN github_commit_sha != ? THEN '' ELSE jenkins_commit_sha END,
                    jenkins_actual_commit_sha = CASE WHEN github_commit_sha != ? THEN '' ELSE jenkins_actual_commit_sha END,
                    github_published_revision = CASE
                        WHEN github_commit_sha != ? THEN -1
                        ELSE github_published_revision
                    END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    commit_sha,
                    now,
                    run_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AppError("Run not found while saving the accepted commit.", 404)

    def set_jenkins_triggered(
        self,
        run_id: str,
        queue_url: str,
        commit_sha: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET jenkins_queue_url = ?, jenkins_build_url = '', jenkins_build_number = NULL,
                    jenkins_status = 'queued', jenkins_result = '', jenkins_commit_sha = ?,
                    jenkins_actual_commit_sha = '', updated_at = ?
                WHERE id = ?
                """,
                (queue_url, commit_sha, now, run_id),
            )
            if cursor.rowcount != 1:
                raise AppError("Run not found while recording the Jenkins build.", 404)
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise AppError("Could not load the Jenkins build state.", 500)
        return self._serialize(row)

    def update_jenkins_state(
        self,
        run_id: str,
        *,
        status: str,
        result: str,
        build_url: str = "",
        build_number: int | None = None,
        actual_commit_sha: str = "",
    ) -> dict[str, Any]:
        if status not in {"queued", "running", "completed", "failed", "cancelled"}:
            raise AppError("Invalid Jenkins build status.", 500)
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET jenkins_status = ?, jenkins_result = ?,
                    jenkins_build_url = CASE WHEN ? = '' THEN jenkins_build_url ELSE ? END,
                    jenkins_build_number = COALESCE(?, jenkins_build_number),
                    jenkins_actual_commit_sha = CASE
                        WHEN ? = '' THEN jenkins_actual_commit_sha
                        ELSE ?
                    END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    result,
                    build_url,
                    build_url,
                    build_number,
                    actual_commit_sha,
                    actual_commit_sha,
                    now,
                    run_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AppError("Run not found while updating Jenkins status.", 404)
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise AppError("Could not load the updated Jenkins build state.", 500)
        return self._serialize(row)

    def transition(
        self,
        run_id: str,
        status: str,
        *,
        worktree: str | None = None,
        exit_code: int | None = None,
    ) -> None:
        allowed = {
            "awaiting_approval": {"running", "failed", "cancelled"},
            "running": {"completed", "failed", "cancelled"},
        }
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            row = connection.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise AppError("Run not found.", 404)
            if status not in allowed.get(row["status"], set()):
                raise AppError(f"Cannot change run status from {row['status']} to {status}.", 409)
            connection.execute(
                """
                UPDATE runs
                SET status = ?, updated_at = ?, worktree = COALESCE(?, worktree),
                    exit_code = COALESCE(?, exit_code)
                WHERE id = ?
                """,
                (status, now, worktree, exit_code, run_id),
            )

    def set_review_status(self, run_id: str, review_status: str) -> dict[str, Any]:
        if (
            not isinstance(review_status, str)
            or review_status not in {"pending", "accepted"}
        ):
            raise AppError("Invalid review status.")
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise AppError("Run not found.", 404)
            if row["status"] not in {"completed", "failed"}:
                raise AppError("Only a completed or failed run can be reviewed.", 409)
            connection.execute(
                "UPDATE runs SET review_status = ?, updated_at = ? WHERE id = ?",
                (review_status, now, run_id),
            )
            updated = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        if updated is None:
            raise AppError("Could not load the reviewed run.", 500)
        return self._serialize(updated)

    def mark_jira_artifacts_uploaded(
        self,
        run_id: str,
        revision_count: int,
        format_version: int,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET jira_uploaded_revision = ?, jira_upload_format_version = ?, updated_at = ?
                WHERE id = ? AND status IN ('completed', 'failed')
                  AND review_status = 'accepted' AND revision_count = ?
                  AND (
                    jira_uploaded_revision != ?
                    OR jira_upload_format_version < ?
                  )
                """,
                (
                    revision_count,
                    format_version,
                    now,
                    run_id,
                    revision_count,
                    revision_count,
                    format_version,
                ),
            )
            if cursor.rowcount != 1:
                raise AppError(
                    "Could not record Jira uploads; the run may no longer be accepted or was already uploaded.",
                    409,
                )
        updated = self.get_run(run_id)
        if updated is None:
            raise AppError("Could not load the run after recording Jira uploads.", 500)
        return updated

    def request_revision(self, run_id: str, feedback: str) -> dict[str, Any]:
        clean_feedback = feedback.strip()
        if not clean_feedback:
            raise AppError("Revision feedback must not be empty.")
        if len(clean_feedback) > MAX_REVISION_FEEDBACK_CHARS:
            raise AppError(
                f"Revision feedback must be {MAX_REVISION_FEEDBACK_CHARS} characters or fewer.",
                413,
            )
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT issue_key, status, revision_feedback, revision_count "
                "FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise AppError("Run not found.", 404)
            if row["status"] not in {"completed", "failed"}:
                raise AppError("Only a completed or failed run can be revised.", 409)
            active = connection.execute(
                "SELECT id FROM runs WHERE issue_key = ? AND id != ? "
                "AND status IN ('awaiting_approval', 'running') LIMIT 1",
                (row["issue_key"], run_id),
            ).fetchone()
            if active:
                raise AppError(f"{row['issue_key']} already has an active run.", 409)

            revision_count = row["revision_count"] + 1
            revision_entry = f"[Revision {revision_count}]\n{clean_feedback}"
            revision_feedback = "\n\n".join(
                part for part in (row["revision_feedback"], revision_entry) if part
            )
            if len(revision_feedback) > MAX_REVISION_CONTEXT_CHARS:
                raise AppError(
                    "The saved revision instructions reached their limit. Start a new issue run instead.",
                    413,
                )
            connection.execute(
                """
                UPDATE runs
                SET status = 'awaiting_approval', updated_at = ?, exit_code = NULL,
                    revision_feedback = ?, revision_count = ?, review_status = 'pending'
                WHERE id = ?
                """,
                (now, revision_feedback, revision_count, run_id),
            )
            updated = connection.execute(
                "SELECT * FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        if updated is None:
            raise AppError("Could not load the revised run.", 500)
        return self._serialize(updated)

    def append_log(self, run_id: str, text: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            row = connection.execute("SELECT log FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise AppError("Run not found.", 404)
            updated = row["log"] + text
            if len(updated) > MAX_LOG_CHARS:
                updated = "[Earlier log output trimmed]\n" + updated[-MAX_LOG_CHARS:]
            connection.execute(
                "UPDATE runs SET log = ?, updated_at = ? WHERE id = ?",
                (updated, now, run_id),
            )

    def get_setting(self, key: str) -> str | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else None

    def set_setting(self, key: str, value: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def set_settings(self, values: dict[str, str]) -> None:
        if any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in values.items()
        ):
            raise AppError("Configuration settings must be text.", 500)
        with closing(self._connect()) as connection, connection:
            connection.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(values.items()),
            )

    def backfill_source_repo_paths(self, source_repo_path: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE runs SET source_repo_path = ? WHERE source_repo_path = ''",
                (source_repo_path,),
            )

    def reset_configuration(self, source_repo_path: str) -> None:
        keys = (
            "source_repo_path", "jira_base_url", "jira_project_key", "jira_email",
            "jenkins_url", "jenkins_job_path", "jenkins_pipeline_job_path",
            "jenkins_username", "jenkins_build_token_job",
        )
        with closing(self._connect()) as connection, connection:
            if source_repo_path:
                connection.execute(
                    "UPDATE runs SET source_repo_path = ? WHERE source_repo_path = ''",
                    (source_repo_path,),
                )
            connection.executemany("DELETE FROM settings WHERE key = ?", [(key,) for key in keys])
            connection.execute(
                "INSERT INTO settings (key, value) VALUES ('configuration_reset', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )

    def has_active_runs(self) -> bool:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT 1 FROM runs WHERE status IN ('awaiting_approval', 'running') LIMIT 1"
            ).fetchone()
        return row is not None

    def has_active_jenkins_builds(self) -> bool:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT 1 FROM runs WHERE jenkins_status IN ('queued', 'running')
                UNION ALL
                SELECT 1 FROM manual_jenkins_builds WHERE status IN ('queued', 'running')
                LIMIT 1
                """
            ).fetchone()
        return row is not None

    def has_active_manual_jenkins_build(self, target: str, branch: str = "") -> bool:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT 1 FROM manual_jenkins_builds
                WHERE target = ? AND branch = ? AND status IN ('queued', 'running')
                LIMIT 1
                """,
                (target, branch),
            ).fetchone()
        return row is not None

    def create_manual_jenkins_build(
        self,
        target: str,
        branch: str,
        queue_url: str,
    ) -> dict[str, Any]:
        build_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO manual_jenkins_builds
                    (id, target, branch, queue_url, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)
                """,
                (build_id, target, branch, queue_url, now, now),
            )
            row = connection.execute(
                "SELECT * FROM manual_jenkins_builds WHERE id = ?",
                (build_id,),
            ).fetchone()
        if row is None:
            raise AppError("Could not save the Jenkins build request.", 500)
        return dict(row)

    def list_manual_jenkins_builds(self, limit: int = 20) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT * FROM manual_jenkins_builds
                WHERE status IN ('queued', 'running')
                   OR id IN (
                       SELECT id FROM manual_jenkins_builds
                       ORDER BY created_at DESC LIMIT ?
                   )
                ORDER BY created_at DESC
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_manual_jenkins_build(
        self,
        build_id: str,
        **values: Any,
    ) -> dict[str, Any]:
        allowed = {
            "build_url",
            "build_number",
            "status",
            "result",
            "actual_commit_sha",
        }
        if not values or set(values) - allowed:
            raise AppError("Invalid Jenkins build status update.", 500)
        assignments = ", ".join(f"{key} = ?" for key in values)
        parameters = [*values.values(), datetime.now(timezone.utc).isoformat(), build_id]
        with closing(self._connect()) as connection, connection:
            connection.execute(
                f"UPDATE manual_jenkins_builds SET {assignments}, updated_at = ? WHERE id = ?",
                parameters,
            )
            row = connection.execute(
                "SELECT * FROM manual_jenkins_builds WHERE id = ?",
                (build_id,),
            ).fetchone()
        if row is None:
            raise AppError("Jenkins build status refers to an unknown build.", 404)
        return dict(row)
