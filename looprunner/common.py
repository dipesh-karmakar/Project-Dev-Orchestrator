#!/usr/bin/env python3
#
# @file      common.py
# @brief     Provides shared LoopRunner configuration and utilities.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-21
# @version   1.0.0
#
# @details   Defines application constants, configuration, validation, keyring
#            helpers, and common error handling.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""Shared configuration and utilities for LoopRunner."""

from __future__ import annotations

import base64
import difflib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlparse
from urllib.request import Request, urlopen


LOG = logging.getLogger("project_dev_orchestrator")
ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-[1-9][0-9]*$")
PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+$")
RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
MAX_REQUEST_BYTES = 16_384
MAX_JQL_CHARS = 4_096
MAX_LOG_CHARS = 200_000
MAX_DIFF_CHARS = 80_000
MAX_REVISION_FEEDBACK_CHARS = 4_000
MAX_REVISION_CONTEXT_CHARS = 12_000
MAX_JIRA_ATTACHMENT_COUNT = 100
MAX_JIRA_ATTACHMENT_BYTES = 50 * 1024 * 1024
MAX_JIRA_ATTACHMENTS_TOTAL_BYTES = 200 * 1024 * 1024
MAX_JIRA_UPLOAD_FILE_BYTES = 50 * 1024 * 1024
MAX_JIRA_UPLOAD_TOTAL_BYTES = 100 * 1024 * 1024
JIRA_ARTIFACT_FORMAT_VERSION = 2
GTEST_DECLARATION_RE = re.compile(
    r"^([+-])\s*TEST(?:_F|_P)?\s*\([^,]+,\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)",
    re.MULTILINE,
)
AGENTS = {"github-copilot": "GitHub Copilot CLI"}


class AppError(Exception):
    """Expected application error with an HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


JIRA_KEYRING_SERVICE = "project-dev-orchestrator"
JENKINS_KEYRING_SERVICE = "project-dev-orchestrator-jenkins"
JENKINS_BUILD_KEYRING_SERVICE = "project-dev-orchestrator-jenkins-build"


def credential_service(config: Config, service: str) -> str:
    return f"{service}-{config.credential_namespace}" if config.credential_namespace else service


def normalize_api_token(value: Any, service_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AppError(f"{service_name} API token must be text.")
    if len(value) > 8192 or any(character in value for character in ("\0", "\r", "\n")):
        raise AppError(f"{service_name} API token has an invalid format.")
    token = value.strip()
    return token or None


def store_keyring_secret(service: str, account: str, token: str, label: str) -> None:
    secret_tool = shutil.which("secret-tool")
    if secret_tool is None:
        raise AppError(
            "The GNOME keyring helper 'secret-tool' is missing. Install libsecret-tools.",
            503,
        )
    try:
        result = subprocess.run(
            [
                secret_tool,
                "store",
                f"--label={label}",
                "service",
                service,
                "account",
                account,
            ],
            input=f"{token}\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise AppError("Could not save the API token to the OS keyring.", 503) from None
    if result.returncode != 0:
        raise AppError(
            "The OS keyring did not save the API token. Check that the keyring is unlocked.",
            503,
        )


def clear_keyring_service(service: str) -> None:
    secret_tool = shutil.which("secret-tool")
    if secret_tool is None:
        raise AppError("Cannot reset configuration: the OS keyring helper is missing.", 503)

    def search() -> bool:
        try:
            result = subprocess.run(
                [secret_tool, "search", "--all", "--unlock", "service", service],
                capture_output=True, text=True, check=False, timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AppError("Could not access the OS keyring during reset.", 503) from exc
        if result.returncode != 0 or result.stderr:
            raise AppError("Could not access the OS keyring during reset.", 503)
        return bool(result.stdout.strip())

    if not search():
        return
    try:
        result = subprocess.run(
            [secret_tool, "clear", "service", service],
            capture_output=True, text=True, check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppError("Could not remove saved credentials from the OS keyring.", 503) from exc
    if result.returncode != 0 or search():
        raise AppError("Could not remove saved credentials from the OS keyring.", 503)


def normalize_jira_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise AppError("JIRA_BASE_URL must be text.")
    base_url = value.strip().rstrip("/")
    try:
        parsed_url = urlparse(base_url)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as exc:
        raise AppError("JIRA_BASE_URL must be an HTTPS Atlassian Cloud site URL.") from exc
    if (
        parsed_url.scheme != "https"
        or not hostname
        or not hostname.lower().endswith(".atlassian.net")
        or parsed_url.path not in ("", "/")
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
        or port not in (None, 443)
    ):
        raise AppError("JIRA_BASE_URL must be an HTTPS Atlassian Cloud site URL.")
    return f"https://{hostname.lower()}"


def normalize_jira_project_key(value: str) -> str:
    if not isinstance(value, str):
        raise AppError("Jira project key must be text.")
    project_key = value.strip().upper()
    if not PROJECT_KEY_RE.fullmatch(project_key):
        raise AppError("Jira project key must start with a letter and contain only letters and digits.")
    return project_key


def normalize_jira_email(value: str) -> str:
    if not isinstance(value, str):
        raise AppError("Jira account email must be text.")
    email = value.strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
        raise AppError("Enter a valid Jira account email.")
    return email


def normalize_jenkins_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise AppError("JENKINS_URL must be text.")
    base_url = value.strip().rstrip("/")
    try:
        parsed_url = urlparse(base_url)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as exc:
        raise AppError("JENKINS_URL must be a valid HTTPS URL.") from exc
    local_http = (
        parsed_url.scheme == "http"
        and hostname in {"localhost", "127.0.0.1", "::1"}
    )
    if (
        parsed_url.scheme != "https"
        and not local_http
        or not hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.query
        or parsed_url.fragment
        or port is not None and not 1 <= port <= 65535
    ):
        raise AppError("JENKINS_URL must be a valid HTTPS URL (HTTP is allowed only on localhost).")
    return f"{parsed_url.scheme}://{parsed_url.netloc.lower()}{parsed_url.path.rstrip('/')}"


def normalize_jenkins_job_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AppError("A Jenkins job path is required.")
    path_segments = value.strip("/").split("/")
    if (
        len(path_segments) < 2
        or len(path_segments) % 2 != 0
        or any(
            segment in {"", ".", ".."}
            or not re.fullmatch(r"[A-Za-z0-9._~ -]+", segment)
            for segment in path_segments
        )
        or any(path_segments[index] != "job" for index in range(0, len(path_segments), 2))
    ):
        raise AppError(
            "The Jenkins path must look like 'job/folder/job/project', without a branch segment."
        )
    return "/".join(path_segments)


def normalize_jenkins_username(value: str) -> str:
    if not isinstance(value, str):
        raise AppError("Jenkins username must be text.")
    username = value.strip()
    if (
        not username
        or len(username) > 255
        or ":" in username
        or any(ord(character) < 32 or ord(character) == 127 for character in username)
    ):
        raise AppError("Enter a valid Jenkins username.")
    return username


def normalize_source_repo_path(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise AppError("A local Git repository path is required.")
    if len(value) > 4096:
        raise AppError("The local Git repository path is too long.")
    if "\0" in value:
        raise AppError("The local Git repository path contains an invalid character.")
    try:
        path = Path(value.strip()).expanduser()
    except (RuntimeError, ValueError) as exc:
        raise AppError("Could not resolve the local Git repository path.") from exc
    if not path.is_absolute():
        raise AppError("Use an absolute path to the local Git repository.")
    try:
        resolved_path = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise AppError("The local Git repository path does not exist.") from exc
    if not resolved_path.is_dir():
        raise AppError("The local Git repository path must be a directory.")
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=resolved_path,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (
        OSError,
        ValueError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ) as exc:
        raise AppError("The selected directory must be a valid Git repository.") from exc
    return Path(result.stdout.strip()).resolve()


def issue_test_marker(issue_key: str) -> str:
    if not ISSUE_KEY_RE.fullmatch(issue_key):
        raise AppError("Cannot create a focused test marker for an invalid Jira issue key.")
    return f"{re.sub(r'[^A-Za-z0-9]', '', issue_key)}_"


@dataclass(frozen=True)
class Config:
    jira_base_url: str
    jira_project_key: str
    jira_email: str
    repo_path: Path
    base_ref: str
    state_dir: Path
    worktree_dir: Path
    host: str
    port: int
    jenkins_url: str = ""
    jenkins_multibranch_job_path: str = ""
    jenkins_pipeline_job_path: str = ""
    jenkins_username: str = ""
    jenkins_build_token_configured: bool = False
    credential_namespace: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        base_url = os.environ.get("JIRA_BASE_URL", "").strip().rstrip("/")
        project_key = os.environ.get("JIRA_PROJECT_KEY", "").strip().upper()
        email = os.environ.get("JIRA_EMAIL", "").strip()
        repo_value = os.environ.get("SOURCE_REPO_PATH", "").strip()
        state_dir = Path(
            os.environ.get(
                "ORCHESTRATOR_STATE_DIR",
                Path.home() / ".local" / "state" / "project-dev-orchestrator",
            )
        ).expanduser()
        worktree_dir = Path(
            os.environ.get(
                "ORCHESTRATOR_WORKTREE_DIR",
                Path.home() / ".local" / "share" / "project-dev-orchestrator" / "worktrees",
            )
        ).expanduser()
        host = os.environ.get("ORCHESTRATOR_HOST", "127.0.0.1").strip()
        jenkins_url = os.environ.get("JENKINS_URL", "").strip()
        jenkins_job_path = os.environ.get("JENKINS_MULTIBRANCH_JOB_PATH", "").strip()
        jenkins_pipeline_path = os.environ.get("JENKINS_PIPELINE_JOB_PATH", "").strip()
        jenkins_username = os.environ.get("JENKINS_USERNAME", "").strip()
        try:
            port = int(os.environ.get("ORCHESTRATOR_PORT", "8765"))
        except ValueError as exc:
            raise AppError("ORCHESTRATOR_PORT must be a valid port number.") from exc

        if base_url:
            base_url = normalize_jira_base_url(base_url)
        if jenkins_url:
            jenkins_url = normalize_jenkins_base_url(jenkins_url)
        if jenkins_job_path:
            try:
                jenkins_job_path = normalize_jenkins_job_path(jenkins_job_path)
            except AppError as exc:
                raise AppError(f"JENKINS_MULTIBRANCH_JOB_PATH is invalid: {exc}") from exc
        if jenkins_pipeline_path:
            try:
                jenkins_pipeline_path = normalize_jenkins_job_path(jenkins_pipeline_path)
            except AppError as exc:
                raise AppError(f"JENKINS_PIPELINE_JOB_PATH is invalid: {exc}") from exc
        if project_key and not PROJECT_KEY_RE.fullmatch(project_key):
            raise AppError("JIRA_PROJECT_KEY must contain only uppercase letters and digits.")
        if host != "127.0.0.1" and not (
            host == "0.0.0.0" and os.environ.get("ORCHESTRATOR_CONTAINER_BIND") == "1"
        ):
            raise AppError("The dashboard must bind to localhost unless container binding is enabled.")
        if not 1 <= port <= 65535:
            raise AppError("ORCHESTRATOR_PORT must be between 1 and 65535.")

        repo_path = (
            Path(repo_value).expanduser()
            if repo_value
            else Path(__file__).resolve().parent.parent / "__set_SOURCE_REPO_PATH__"
        )
        return cls(
            jira_base_url=base_url,
            jira_project_key=project_key,
            jira_email=email,
            repo_path=repo_path.resolve(),
            base_ref=os.environ.get("SOURCE_BASE_REF", "HEAD").strip() or "HEAD",
            state_dir=state_dir.resolve(),
            worktree_dir=worktree_dir.resolve(),
            host=host,
            port=port,
            jenkins_url=jenkins_url,
            jenkins_multibranch_job_path=jenkins_job_path.strip("/"),
            jenkins_pipeline_job_path=jenkins_pipeline_path,
            jenkins_username=jenkins_username,
        )


def adf_to_text(value: Any) -> str:
    """Extract readable text from Jira's Atlassian Document Format."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (adf_to_text(item) for item in value)))
    if not isinstance(value, dict):
        return ""
    text = value.get("text", "")
    nested = adf_to_text(value.get("content", []))
    parts = [part for part in (text, nested) if part]
    separator = "\n" if value.get("type") in ("paragraph", "heading", "listItem") else ""
    return separator.join(parts)
