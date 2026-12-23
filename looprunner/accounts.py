# @file      accounts.py
# @brief     Manages LoopRunner accounts and sessions.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Handles account authentication, session state, and user profiles.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner accounts component."""

from __future__ import annotations

from typing import Any
from pathlib import Path
from contextlib import closing
import hashlib
import hmac
import os
import re
from dataclasses import replace
import secrets
import sqlite3
import threading
import time
import uuid
from .common import (
    AppError,
    Config,
)
from .orchestrator import Orchestrator


class AccountManager:
    SESSION_SECONDS = 12 * 60 * 60

    def __init__(self, config: Config) -> None:
        self.config = config
        self.database_path = config.state_dir / "accounts.sqlite3"
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.database_path)) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                    password_scheme TEXT NOT NULL, salt BLOB NOT NULL, password_hash BLOB NOT NULL
                )"""
            )
        os.chmod(self.database_path, 0o600)
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[str, str, float]] = {}
        self._attempts: list[float] = []
        self._profiles: dict[str, Orchestrator] = {}

    @staticmethod
    def _email(value: Any) -> str:
        if not isinstance(value, str) or len(value) > 255:
            raise AppError("Enter a valid email address.")
        email = value.strip().lower()
        if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
            raise AppError("Enter a valid email address.")
        return email

    @staticmethod
    def _password(value: Any, *, creating: bool = False) -> bytes:
        if not isinstance(value, str):
            raise AppError("Enter a password.")
        try:
            password = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise AppError("Enter a valid password.") from exc
        if not password or len(password) > 1024 or (creating and len(value) < 8):
            raise AppError("Password must contain at least 8 characters and at most 1024 bytes.")
        return password

    @staticmethod
    def _hash(password: bytes, salt: bytes) -> bytes:
        return hashlib.scrypt(password, salt=salt, n=16384, r=8, p=1, dklen=32)

    def _check_attempt_limit(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._attempts = [attempt for attempt in self._attempts if now - attempt < 60]
            if len(self._attempts) >= 30:
                raise AppError("Too many sign-in or registration attempts. Try again in a minute.", 429)
            self._attempts.append(now)

    def register(self, email_value: Any, password_value: Any) -> tuple[str, str]:
        self._check_attempt_limit()
        email = self._email(email_value)
        password = self._password(password_value, creating=True)
        user_id, salt = uuid.uuid4().hex, secrets.token_bytes(16)
        password_hash = self._hash(password, salt)
        try:
            with closing(sqlite3.connect(self.database_path)) as connection, connection:
                connection.execute(
                    "INSERT INTO accounts VALUES (?, ?, ?, ?, ?)",
                    (user_id, email, "scrypt-16384-8-1", salt, password_hash),
                )
        except sqlite3.IntegrityError as exc:
            raise AppError("An account with this email already exists.", 409) from exc
        return user_id, email

    def login(self, email_value: Any, password_value: Any) -> tuple[str, str]:
        self._check_attempt_limit()
        email = self._email(email_value)
        password = self._password(password_value)
        with closing(sqlite3.connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT id, password_scheme, salt, password_hash FROM accounts WHERE email = ?",
                (email,),
            ).fetchone()
        if row and row[1] != "scrypt-16384-8-1":
            raise AppError("This account uses an unsupported password format.", 500)
        candidate = self._hash(password, row[2] if row else bytes(16))
        if row is None or not hmac.compare_digest(candidate, row[3]):
            raise AppError("Incorrect email or password.", 401)
        return row[0], email

    def new_session(self, user_id: str, email: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sessions = {
                key: value for key, value in self._sessions.items() if value[2] > now
            }
            self._sessions[token] = (user_id, email, now + self.SESSION_SECONDS)
        return token

    def session(self, token: str) -> tuple[str, str] | None:
        with self._lock:
            session = self._sessions.get(token)
            if session and session[2] > time.monotonic():
                return session[0], session[1]
            self._sessions.pop(token, None)
            return None

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)

    def profile(self, user_id: str) -> Orchestrator:
        with self._lock:
            if user_id not in self._profiles:
                state_root = self.config.state_dir / "users"
                state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                worktree = self.config.worktree_dir / user_id
                worktree.mkdir(parents=True, exist_ok=True, mode=0o700)
                config = replace(
                    self.config,
                    jira_base_url="", jira_project_key="", jira_email="",
                    repo_path=Path(__file__).resolve().parent.parent / "__set_SOURCE_REPO_PATH__",
                    state_dir=state_root / user_id, worktree_dir=worktree,
                    jenkins_url="", jenkins_multibranch_job_path="",
                    jenkins_pipeline_job_path="", jenkins_username="",
                    jenkins_build_token_configured=False, credential_namespace=user_id,
                )
                self._profiles[user_id] = Orchestrator(config)
            return self._profiles[user_id]
