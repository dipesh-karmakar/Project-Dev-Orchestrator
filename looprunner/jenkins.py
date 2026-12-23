# @file      jenkins.py
# @brief     Integrates LoopRunner with Jenkins.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Authenticates Jenkins requests and manages build operations.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner Jenkins component."""

from __future__ import annotations

from typing import Any
from urllib.error import HTTPError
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
from urllib.parse import urljoin
from urllib.request import urlopen
from urllib.parse import urlparse
from .common import (
    AppError,
    Config,
    JENKINS_BUILD_KEYRING_SERVICE,
    JENKINS_KEYRING_SERVICE,
    credential_service,
)


class JenkinsClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._token: str | None = None
        self._token_lock = threading.Lock()

    def _build_token_account(self) -> str:
        return f"{self.config.jenkins_url}/{self.config.jenkins_pipeline_job_path}"

    def _get_build_token(self) -> str:
        secret_tool = shutil.which("secret-tool")
        if secret_tool is None:
            raise AppError("The OS keyring helper 'secret-tool' is missing.", 503)
        try:
            result = subprocess.run(
                [
                    secret_tool,
                    "lookup",
                    "service",
                    credential_service(self.config, JENKINS_BUILD_KEYRING_SERVICE),
                    "account",
                    self._build_token_account(),
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AppError("Could not read the Jenkins build token from the OS keyring.", 503) from exc
        token = result.stdout.strip()
        if result.returncode != 0 or not token:
            raise AppError("No Jenkins build token is available for this job in the OS keyring.", 503)
        return token

    @property
    def connection_configured(self) -> bool:
        return bool(self.config.jenkins_url and self.config.jenkins_username)

    @property
    def configured(self) -> bool:
        return bool(
            self.connection_configured
            and (
                self.config.jenkins_pipeline_job_path
                or self.config.jenkins_multibranch_job_path
            )
        )

    @property
    def pipeline_builds_configured(self) -> bool:
        return bool(self.connection_configured and self.config.jenkins_pipeline_job_path)

    @property
    def branch_builds_configured(self) -> bool:
        return bool(self.connection_configured and self.config.jenkins_multibranch_job_path)

    def _get_token(self) -> str:
        if self._token:
            return self._token
        with self._token_lock:
            if self._token:
                return self._token
            if not self.config.jenkins_username:
                raise AppError("Set JENKINS_USERNAME before connecting Jenkins.", 503)
            secret_tool = shutil.which("secret-tool")
            if secret_tool is None:
                raise AppError(
                    "The GNOME keyring helper 'secret-tool' is missing. Install "
                    "libsecret-tools and store the Jenkins API token as described in README.md.",
                    503,
                )
            try:
                result = subprocess.run(
                    [
                        secret_tool,
                        "lookup",
                        "service",
                        credential_service(self.config, JENKINS_KEYRING_SERVICE),
                        "account",
                        self.config.jenkins_username,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise AppError("Could not read the Jenkins token from the OS keyring.", 503) from exc
            token = result.stdout.strip()
            if result.returncode != 0 or not token:
                raise AppError(
                    "No Jenkins API token is stored in the OS keyring for JENKINS_USERNAME.",
                    503,
                )
            self._token = token
            return token

    def _authorized_request(
        self,
        url: str,
        *,
        method: str = "GET",
        timeout: int = 20,
        api_token: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        token = api_token if api_token is not None else self._get_token()
        credential = base64.b64encode(
            f"{self.config.jenkins_username}:{token}".encode("utf-8")
        ).decode("ascii")
        request = Request(
            url,
            data=b"" if method == "POST" else None,
            method=method,
            headers={
                "Accept": "application/json",
            },
        )
        request.add_unredirected_header("Authorization", f"Basic {credential}")
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.status, dict(response.headers.items()), response.read()
        except HTTPError as exc:
            if exc.code == 401:
                raise AppError(
                    "Jenkins returned HTTP 401 Unauthorized. Check the Jenkins username and API token.",
                    502,
                ) from exc
            if exc.code == 403:
                raise AppError(
                    "Jenkins returned HTTP 403 Forbidden. Check the account's permission to read the requested Jenkins resource.",
                    502,
                ) from exc
            raise AppError(f"Jenkins returned HTTP {exc.code} for the requested operation.", 502) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AppError(f"Could not connect to Jenkins: {exc.reason if isinstance(exc, URLError) else exc}", 502) from exc

    def _job_url(self, branch: str) -> str:
        base_url = self.config.jenkins_url.rstrip("/")
        job_path = "/".join(
            quote(segment, safe="") for segment in self.config.jenkins_multibranch_job_path.split("/")
        )
        return f"{base_url}/{job_path}/job/{quote(branch, safe='')}"

    def _pipeline_url(self) -> str:
        base_url = self.config.jenkins_url.rstrip("/")
        job_path = "/".join(
            quote(segment, safe="")
            for segment in self.config.jenkins_pipeline_job_path.split("/")
        )
        return f"{base_url}/{job_path}"

    def _validate_server_url(self, url: str) -> str:
        base_url = urlparse(self.config.jenkins_url)
        candidate = urlparse(urljoin(f"{self.config.jenkins_url.rstrip('/')}/", url))
        base_path = base_url.path.rstrip("/")
        if (
            candidate.scheme != base_url.scheme
            or candidate.netloc != base_url.netloc
            or candidate.username is not None
            or candidate.password is not None
            or candidate.query
            or candidate.fragment
            or not candidate.path.startswith(f"{base_path}/")
        ):
            raise AppError("Jenkins returned a queue or build URL outside the configured server.", 502)
        return candidate.geturl()

    def _get_json(self, url: str, *, api_token: str | None = None) -> dict[str, Any]:
        _, _, body = self._authorized_request(url, api_token=api_token)
        try:
            result = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AppError("Jenkins returned an invalid JSON response.", 502) from exc
        if not isinstance(result, dict):
            raise AppError("Jenkins returned a malformed JSON response.", 502)
        return result

    def validate_credentials(self, api_token: str | None = None) -> None:
        if not self.connection_configured:
            raise AppError(
                "Set the Jenkins URL and username before connecting.",
                503,
            )
        has_pipeline_path = bool(self.config.jenkins_pipeline_job_path)
        has_multibranch_path = bool(self.config.jenkins_multibranch_job_path)
        if not has_pipeline_path and not has_multibranch_path:
            identity = self._get_json(
                f"{self.config.jenkins_url.rstrip('/')}/whoAmI/api/json"
                "?tree=name,authenticated",
                api_token=api_token,
            )
            if identity.get("authenticated") is not True:
                raise AppError("Jenkins did not authenticate the configured user.", 502)
            if identity.get("name") != self.config.jenkins_username:
                raise AppError("Jenkins authenticated a different user.", 502)
            return
        for job_url in (
            self._pipeline_url() if has_pipeline_path else "",
            self._job_url_for_path(self.config.jenkins_multibranch_job_path)
            if has_multibranch_path
            else "",
        ):
            if not job_url:
                continue
            job = self._get_json(f"{job_url}/api/json?tree=name,url", api_token=api_token)
            if not isinstance(job.get("name"), str) or not job["name"]:
                raise AppError("Jenkins returned incomplete job details.", 502)
            if job.get("url"):
                if not isinstance(job["url"], str):
                    raise AppError("Jenkins returned an invalid job URL.", 502)
                self._validate_server_url(job["url"])

    def _job_url_for_path(self, job_path_value: str) -> str:
        job_path = "/".join(
            quote(segment, safe="") for segment in job_path_value.split("/")
        )
        return f"{self.config.jenkins_url.rstrip('/')}/{job_path}"

    def trigger_pipeline_build(self) -> str:
        if not self.pipeline_builds_configured:
            raise AppError(
                "Configure a Jenkins regular Pipeline job path before triggering a base build.",
                503,
            )
        job_url = self._pipeline_url()
        job = self._get_json(f"{job_url}/api/json?tree=name,url,_class")
        if job.get("_class") not in {
            "org.jenkinsci.plugins.workflow.job.WorkflowJob",
            "hudson.model.FreeStyleProject",
        }:
            raise AppError(
                "The configured base job is not a regular Jenkins Pipeline or freestyle job.",
                409,
            )
        trigger_url = f"{job_url}/build"
        if self.config.jenkins_build_token_configured:
            trigger_url += f"?{urlencode({'token': self._get_build_token()})}"
        _, headers, _ = self._authorized_request(trigger_url, method="POST")
        location = next(
            (value for key, value in headers.items() if key.lower() == "location"),
            "",
        )
        if not location:
            raise AppError("Jenkins accepted no queue location for the build request.", 502)
        return self._validate_server_url(location)

    def list_multibranch_branches(self) -> list[str]:
        if not self.branch_builds_configured:
            raise AppError(
                "Configure a Jenkins multibranch job path to list branches.",
                503,
            )
        response = self._get_json(
            f"{self._job_url_for_path(self.config.jenkins_multibranch_job_path)}"
            "/api/json?tree=jobs[name]"
        )
        jobs = response.get("jobs")
        if not isinstance(jobs, list):
            raise AppError("Jenkins returned an invalid multibranch jobs list.", 502)
        branches: list[str] = []
        for job in jobs:
            if not isinstance(job, dict):
                raise AppError("Jenkins returned an invalid multibranch job entry.", 502)
            name = job.get("name")
            if not isinstance(name, str) or not name or len(name) > 255 or any(
                ord(character) < 32 or ord(character) == 127 for character in name
            ):
                raise AppError("Jenkins returned an invalid branch name.", 502)
            branches.append(name)
        return sorted(set(branches), key=str.casefold)

    def trigger_branch_build(self, branch: str) -> str:
        if not self.branch_builds_configured:
            raise AppError(
                "Configure JENKINS_URL, JENKINS_MULTIBRANCH_JOB_PATH, and JENKINS_USERNAME first.",
                503,
            )
        if not isinstance(branch, str) or not branch.strip() or len(branch) > 255 or any(
            ord(character) < 32 or ord(character) == 127 for character in branch
        ):
            raise AppError("Select a valid Jenkins branch.", 400)
        job_url = self._job_url(branch)
        self._get_json(f"{job_url}/api/json?tree=name,url")
        _, headers, _ = self._authorized_request(f"{job_url}/build", method="POST")
        location = next(
            (value for key, value in headers.items() if key.lower() == "location"),
            "",
        )
        if not location:
            raise AppError("Jenkins accepted no queue location for the build request.", 502)
        return self._validate_server_url(location)

    @staticmethod
    def _built_commit_sha(build: dict[str, Any]) -> str:
        actions = build.get("actions", [])
        if not isinstance(actions, list):
            return ""
        for action in actions:
            if not isinstance(action, dict):
                continue
            for key in ("lastBuiltRevision", "revision"):
                revision = action.get(key)
                if not isinstance(revision, dict):
                    continue
                candidates = [revision.get("SHA1")]
                branches = revision.get("branches", [])
                if isinstance(branches, list):
                    candidates.extend(
                        branch.get("SHA1")
                        for branch in branches
                        if isinstance(branch, dict)
                    )
                for candidate in candidates:
                    if isinstance(candidate, str) and re.fullmatch(r"[0-9a-fA-F]{40,64}", candidate):
                        return candidate.lower()
        return ""

    def refresh_build(
        self,
        queue_url: str,
        expected_commit_sha: str | None,
        build_url: str = "",
    ) -> dict[str, Any]:
        build_tree = urlencode(
            {
                "tree": (
                    "number,url,building,result,"
                    "actions[lastBuiltRevision[SHA1,branches[SHA1]],revision[SHA1]]"
                )
            }
        )
        if build_url:
            build = self._get_json(
                f"{self._validate_server_url(build_url).rstrip('/')}/api/json?{build_tree}"
            )
        else:
            queue = self._get_json(
                f"{self._validate_server_url(queue_url).rstrip('/')}/api/json"
            )
            if queue.get("cancelled") is True:
                return {"status": "cancelled", "result": "CANCELLED"}
            executable = queue.get("executable")
            if not isinstance(executable, dict):
                return {"status": "queued", "result": ""}
            raw_url = executable.get("url")
            if not isinstance(raw_url, str) or not raw_url:
                raise AppError("Jenkins returned a queue entry without a build URL.", 502)
            build_url = self._validate_server_url(raw_url)
            build = self._get_json(
                f"{build_url.rstrip('/')}/api/json?{build_tree}"
            )

        raw_build_url = build.get("url", build_url)
        if not isinstance(raw_build_url, str) or not raw_build_url:
            raise AppError("Jenkins returned a build without a URL.", 502)
        result = build.get("result")
        actual_commit_sha = self._built_commit_sha(build)
        if build.get("building") is True:
            status = "running"
        elif result == "SUCCESS":
            if expected_commit_sha is None:
                status = "completed"
            elif not actual_commit_sha:
                status = "failed"
                result = "COMMIT_UNVERIFIED"
            elif actual_commit_sha != expected_commit_sha.lower():
                status = "failed"
                result = "COMMIT_MISMATCH"
            else:
                status = "completed"
        elif result in {"FAILURE", "ABORTED", "UNSTABLE", "NOT_BUILT"}:
            status = "failed"
        else:
            raise AppError("Jenkins returned an unknown build state.", 502)
        return {
            "status": status,
            "result": str(result or ""),
            "build_url": self._validate_server_url(raw_build_url),
            "build_number": build.get("number"),
            "actual_commit_sha": actual_commit_sha,
        }
