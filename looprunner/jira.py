# @file      jira.py
# @brief     Integrates LoopRunner with Jira.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Authenticates Jira requests and manages issues and attachments.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner Jira component."""

from __future__ import annotations

from typing import Any
from urllib.error import HTTPError
from pathlib import Path
from urllib.request import Request
from urllib.error import URLError
import base64
import json
from urllib.parse import quote
import re
import shutil
import subprocess
import threading
from urllib.parse import urlencode
from urllib.request import urlopen
from urllib.parse import urlparse
import uuid
from .common import (
    AppError,
    Config,
    ISSUE_KEY_RE,
    JIRA_KEYRING_SERVICE,
    LOG,
    MAX_JIRA_ATTACHMENTS_TOTAL_BYTES,
    MAX_JIRA_ATTACHMENT_BYTES,
    MAX_JIRA_ATTACHMENT_COUNT,
    MAX_JIRA_UPLOAD_FILE_BYTES,
    MAX_JIRA_UPLOAD_TOTAL_BYTES,
    MAX_JQL_CHARS,
    PROJECT_KEY_RE,
    adf_to_text,
    credential_service,
    normalize_jira_base_url,
)


class JiraClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._token: str | None = None
        self._token_lock = threading.Lock()
        self._authentication_validated = False
        self._authentication_lock = threading.Lock()

    def _get_token(self) -> str:
        if self._token:
            return self._token
        with self._token_lock:
            if self._token:
                return self._token
            if not self.config.jira_email:
                raise AppError("Set JIRA_EMAIL before connecting Jira.", 503)
            secret_tool = shutil.which("secret-tool")
            if secret_tool is None:
                raise AppError(
                    "The GNOME keyring helper 'secret-tool' is missing. Install "
                    "libsecret-tools and store the Jira API token as described in README.md.",
                    503,
                )
            try:
                result = subprocess.run(
                    [
                        secret_tool,
                        "lookup",
                        "service",
                        credential_service(self.config, JIRA_KEYRING_SERVICE),
                        "account",
                        self.config.jira_email,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AppError("Could not read the Jira token from the OS keyring.", 503) from exc
            token = result.stdout.strip()
            if result.returncode != 0 or not token:
                raise AppError(
                    "No Jira API token is stored in the OS keyring for JIRA_EMAIL.",
                    503,
                )
            self._token = token
            return token

    def _request_json(
        self,
        path: str,
        query: dict[str, str] | None = None,
        *,
        base_url: str | None = None,
        api_token: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.jira_base_url or not self.config.jira_project_key:
            raise AppError("Set JIRA_BASE_URL and JIRA_PROJECT_KEY before connecting Jira.", 503)
        if not self.config.jira_email:
            raise AppError("Set JIRA_EMAIL before connecting Jira.", 503)
        token = api_token if api_token is not None else self._get_token()
        request_base_url = normalize_jira_base_url(base_url or self.config.jira_base_url)
        url = f"{request_base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        credentials = base64.b64encode(
            f"{self.config.jira_email}:{token}".encode("utf-8")
        ).decode("ascii")
        request = Request(
            url,
            headers={
                "Accept": "application/json",
                "Authorization": f"Basic {credentials}",
                "User-Agent": "LoopRunner/1.0.0",
            },
        )
        try:
            with urlopen(request, timeout=20) as response:
                payload = response.read(2_000_001)
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise AppError(
                    "Jira rejected the API credentials or the account lacks project access.",
                    502,
                ) from exc
            raise AppError(f"Jira API returned HTTP {exc.code}.", 502) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AppError("Could not connect to Jira. Check JIRA_BASE_URL and network access.", 502) from exc
        if len(payload) > 2_000_000:
            raise AppError("Jira response was unexpectedly large.", 502)
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise AppError("Jira returned invalid JSON.", 502) from exc
        if not isinstance(result, dict):
            raise AppError("Jira returned an unexpected response.", 502)
        return result

    def upload_attachments(
        self,
        issue_key: str,
        files: list[tuple[str, str, bytes]],
        *,
        base_url: str | None = None,
    ) -> list[dict[str, Any]]:
        if not ISSUE_KEY_RE.fullmatch(issue_key):
            raise AppError("Invalid Jira issue key.")
        if not files:
            raise AppError("There are no artifacts to upload.")
        upload_base_url = normalize_jira_base_url(base_url or self.config.jira_base_url)

        total_size = 0
        boundary = f"----ProjectDevOrchestrator{uuid.uuid4().hex}"
        body = bytearray()
        for filename, mime_type, content in files:
            if (
                not isinstance(filename, str)
                or not filename
                or Path(filename).name != filename
                or any(character in filename for character in ('"', "\r", "\n"))
                or not isinstance(mime_type, str)
                or not mime_type
                or not isinstance(content, bytes)
            ):
                raise AppError("Invalid Jira upload artifact.")
            if len(content) > MAX_JIRA_UPLOAD_FILE_BYTES:
                raise AppError(f"Upload artifact {filename!r} exceeds the 50 MiB limit.", 413)
            total_size += len(content)
            if total_size > MAX_JIRA_UPLOAD_TOTAL_BYTES:
                raise AppError("The Jira upload artifacts exceed the 100 MiB total limit.", 413)
            body.extend(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                    f"Content-Type: {mime_type}\r\n\r\n"
                ).encode("ascii")
            )
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("ascii"))

        token = self._get_token()
        credentials = base64.b64encode(
            f"{self.config.jira_email}:{token}".encode("utf-8")
        ).decode("ascii")
        request = Request(
            f"{upload_base_url}/rest/api/3/issue/"
            f"{quote(issue_key, safe='-')}/attachments",
            data=bytes(body),
            headers={
                "Accept": "application/json",
                "Authorization": f"Basic {credentials}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "LoopRunner/1.0.0",
                "X-Atlassian-Token": "no-check",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = response.read(1_000_001)
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise AppError(
                    "Jira rejected the artifact upload; check project access and Create attachments permission.",
                    502,
                ) from exc
            raise AppError(f"Jira artifact upload failed (HTTP {exc.code}).", 502) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AppError("Could not upload artifacts to Jira.", 502) from exc
        if len(payload) > 1_000_000:
            raise AppError("Jira upload confirmation was unexpectedly large.", 502)
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise AppError("Jira returned an invalid upload confirmation.", 502) from exc
        if not isinstance(result, list) or len(result) != len(files) or any(
            not isinstance(item, dict) for item in result
        ):
            raise AppError("Jira returned an incomplete upload confirmation.", 502)
        return result

    def add_comment(
        self,
        issue_key: str,
        body: dict[str, Any],
        *,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        if not ISSUE_KEY_RE.fullmatch(issue_key):
            raise AppError("Invalid Jira issue key.")
        if not isinstance(body, dict):
            raise AppError("Jira comment body must be an Atlassian Document.")
        comment_base_url = normalize_jira_base_url(base_url or self.config.jira_base_url)
        token = self._get_token()
        credentials = base64.b64encode(
            f"{self.config.jira_email}:{token}".encode("utf-8")
        ).decode("ascii")
        request = Request(
            f"{comment_base_url}/rest/api/3/issue/"
            f"{quote(issue_key, safe='-')}/comment",
            data=json.dumps({"body": body}, ensure_ascii=False).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/json",
                "User-Agent": "LoopRunner/1.0.0",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = response.read(1_000_001)
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise AppError(
                    "Jira rejected the comment; check project access and Add comments permission.",
                    502,
                ) from exc
            raise AppError(f"Jira comment creation failed (HTTP {exc.code}).", 502) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AppError("Could not add the artifact comment to Jira.", 502) from exc
        if len(payload) > 1_000_000:
            raise AppError("Jira comment confirmation was unexpectedly large.", 502)
        try:
            result = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise AppError("Jira returned an invalid comment confirmation.", 502) from exc
        if not isinstance(result, dict) or not result.get("id"):
            raise AppError("Jira returned an incomplete comment confirmation.", 502)
        return result

    @property
    def default_jql(self) -> str:
        return f'project = "{self.config.jira_project_key}" ORDER BY created DESC'

    def validate_credentials(self, api_token: str | None = None) -> None:
        if api_token is not None:
            self._request_json("/rest/api/3/myself", api_token=api_token)
            return
        if not self._authentication_validated:
            with self._authentication_lock:
                if not self._authentication_validated:
                    self._request_json("/rest/api/3/myself")
                    self._authentication_validated = True

    def search_issues(self, jql: str | None = None) -> list[dict[str, Any]]:
        project_key = self.config.jira_project_key
        if not PROJECT_KEY_RE.fullmatch(project_key):
            raise AppError("JIRA_PROJECT_KEY is not configured correctly.", 503)
        if jql is not None and not isinstance(jql, str):
            raise AppError("JQL query must be text.")
        query = self.default_jql if jql is None else jql.strip()
        if not query:
            raise AppError("Enter a JQL query.")
        if len(query) > MAX_JQL_CHARS:
            raise AppError(f"JQL query must be {MAX_JQL_CHARS} characters or fewer.")
        self.validate_credentials()
        params = {
            "jql": query,
            "maxResults": "100",
            "fields": "summary,status,assignee,issuetype,priority,description,updated",
        }
        issues: list[dict[str, Any]] = []
        for _ in range(10):
            response = self._request_json("/rest/api/3/search/jql", params)
            page_items = response.get("issues", [])
            if not isinstance(page_items, list):
                raise AppError("Jira returned a malformed issue list.", 502)
            issues.extend(self._normalize_issue(item) for item in page_items if isinstance(item, dict))
            next_token = response.get("nextPageToken")
            if not next_token or response.get("isLast") is True:
                break
            params["nextPageToken"] = str(next_token)
        else:
            raise AppError(
                "Jira returned more than 1000 issues. Narrow the project query before retrying.",
                502,
            )
        return issues

    def get_issue(
        self,
        issue_key: str,
        *,
        include_attachments: bool = False,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        if not ISSUE_KEY_RE.fullmatch(issue_key):
            raise AppError("Invalid Jira issue key.")
        fields = "summary,description,attachment" if include_attachments else "summary,description"
        path = f"/rest/api/3/issue/{quote(issue_key, safe='-')}"
        query = {"fields": fields}
        if base_url:
            response = self._request_json(path, query, base_url=base_url)
        else:
            response = self._request_json(path, query)
        if include_attachments:
            issue_fields = response.get("fields")
            if not isinstance(issue_fields, dict):
                raise AppError("Jira returned malformed issue fields.", 502)
            attachments = issue_fields.get("attachment", [])
            if attachments is not None and (
                not isinstance(attachments, list)
                or any(not isinstance(attachment, dict) for attachment in attachments)
            ):
                raise AppError("Jira returned malformed attachment metadata.", 502)
        return self._normalize_issue(response)

    def download_attachments(
        self,
        attachments: list[dict[str, Any]],
        destination: Path,
    ) -> list[Path]:
        if len(attachments) > MAX_JIRA_ATTACHMENT_COUNT:
            raise AppError(
                f"The issue has more than {MAX_JIRA_ATTACHMENT_COUNT} attachments; "
                "the agent run was not started.",
                413,
            )
        prepared: list[tuple[str, str, str, int]] = []
        total_size = 0
        for attachment in attachments:
            if not isinstance(attachment, dict):
                raise AppError("Jira returned malformed attachment metadata.", 502)
            attachment_id = str(attachment.get("id", ""))
            filename = attachment.get("filename")
            content_url = attachment.get("content")
            size = attachment.get("size")
            if (
                not attachment_id.isdigit()
                or not isinstance(filename, str)
                or not filename
                or not isinstance(content_url, str)
                or not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
            ):
                raise AppError("Jira returned malformed attachment metadata.", 502)
            try:
                parsed_content_url = urlparse(content_url)
                content_port = parsed_content_url.port
            except ValueError as exc:
                raise AppError("Jira returned an invalid attachment content URL.", 502) from exc
            expected_host = urlparse(self.config.jira_base_url).hostname
            expected_content_path = re.fullmatch(
                rf"(?:/jira)?/rest/api/3/attachment/content/{re.escape(attachment_id)}",
                parsed_content_url.path,
            )
            if (
                parsed_content_url.scheme != "https"
                or parsed_content_url.hostname != expected_host
                or content_port not in (None, 443)
                or parsed_content_url.username is not None
                or parsed_content_url.password is not None
                or parsed_content_url.query
                or parsed_content_url.fragment
                or expected_content_path is None
            ):
                raise AppError("Jira returned an invalid attachment content URL.", 502)
            if size > MAX_JIRA_ATTACHMENT_BYTES:
                raise AppError(
                    f"Jira attachment {filename!r} exceeds the per-file download limit.",
                    413,
                )
            total_size += size
            if total_size > MAX_JIRA_ATTACHMENTS_TOTAL_BYTES:
                raise AppError("The Jira attachments exceed the total download limit.", 413)
            filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
            safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename)[:120]
            if safe_filename in {"", ".", ".."}:
                safe_filename = "attachment"
            prepared.append((attachment_id, safe_filename, parsed_content_url.path, size))

        downloaded: list[Path] = []
        for index, (attachment_id, filename, content_path, expected_size) in enumerate(prepared, 1):
            target = destination / f"{index:03d}-{attachment_id}-{filename}"
            self._download_attachment(attachment_id, content_path, target, expected_size)
            downloaded.append(target)
        return downloaded

    def _download_attachment(
        self,
        attachment_id: str,
        content_path: str,
        target: Path,
        expected_size: int,
    ) -> None:
        token = self._get_token()
        credentials = base64.b64encode(
            f"{self.config.jira_email}:{token}".encode("utf-8")
        ).decode("ascii")
        url = f"{self.config.jira_base_url}{content_path}?redirect=false"
        request = Request(
            url,
            headers={
                "Accept": "*/*",
                "Authorization": f"Basic {credentials}",
                "User-Agent": "LoopRunner/1.0.0",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = response.read(MAX_JIRA_ATTACHMENT_BYTES + 1)
        except HTTPError as exc:
            raise AppError(
                f"Jira could not download attachment {attachment_id} (HTTP {exc.code}).",
                502,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AppError(
                f"Could not download Jira attachment {attachment_id}.",
                502,
            ) from exc
        if len(payload) > MAX_JIRA_ATTACHMENT_BYTES or len(payload) != expected_size:
            raise AppError(
                f"Jira attachment {attachment_id} did not match its reported size.",
                502,
            )
        temporary = target.with_name(f"{target.name}.download")
        try:
            temporary.write_bytes(payload)
            temporary.replace(target)
            target.chmod(0o400)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                LOG.exception("Could not remove incomplete attachment download %s", temporary)
            raise AppError(f"Could not save Jira attachment {attachment_id}.", 500) from exc

    @staticmethod
    def _normalize_issue(issue: dict[str, Any]) -> dict[str, Any]:
        fields = issue.get("fields", {})
        if not isinstance(fields, dict):
            fields = {}
        status = fields.get("status")
        assignee = fields.get("assignee")
        issue_type = fields.get("issuetype")
        priority = fields.get("priority")
        raw_attachments = fields.get("attachment", [])
        attachments = []
        if isinstance(raw_attachments, list):
            for attachment in raw_attachments:
                if isinstance(attachment, dict):
                    attachments.append(
                        {
                            "id": str(attachment.get("id", "")),
                            "filename": str(attachment.get("filename", "")),
                            "content": str(attachment.get("content", "")),
                            "mimeType": str(attachment.get("mimeType", "application/octet-stream")),
                            "size": attachment.get("size", 0),
                        }
                    )
        return {
            "key": str(issue.get("key", "")),
            "summary": str(fields.get("summary", "")),
            "description": adf_to_text(fields.get("description")),
            "status": str(status.get("name", "Unknown")) if isinstance(status, dict) else "Unknown",
            "assignee": str(assignee.get("displayName", "Unassigned"))
            if isinstance(assignee, dict)
            else "Unassigned",
            "type": str(issue_type.get("name", "Issue"))
            if isinstance(issue_type, dict)
            else "Issue",
            "priority": str(priority.get("name", "Unprioritized"))
            if isinstance(priority, dict)
            else "Unprioritized",
            "updated": str(fields.get("updated", "")),
            "attachments": attachments,
        }
