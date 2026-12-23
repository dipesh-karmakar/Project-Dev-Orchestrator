# @file      http.py
# @brief     Serves the LoopRunner dashboard and HTTP API.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Routes dashboard requests and enforces local host and origin checks.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner HTTP component."""

from __future__ import annotations

from typing import Any
from http.server import BaseHTTPRequestHandler
from http.cookies import CookieError
from pathlib import Path
from http.cookies import SimpleCookie
import json
from urllib.parse import urlparse
from .common import (
    AGENTS,
    AppError,
    LOG,
    MAX_REQUEST_BYTES,
    RUN_ID_RE,
)
from .accounts import AccountManager
from .orchestrator import Orchestrator


def make_handler(accounts: AccountManager, web_root: Path, port: int) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "LoopRunner/1.0.0"

        def _send_json(
            self, data: dict[str, Any], status: int = 200, cookie: str | None = None
        ) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if cookie is not None:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                LOG.debug("Client disconnected before the response was sent.")

        def _check_local_request(self, require_origin: bool = False) -> None:
            allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
            if self.headers.get("Host", "") not in allowed_hosts:
                raise AppError("Requests must target the local dashboard host.", 403)
            origin = self.headers.get("Origin")
            if origin:
                parsed = urlparse(origin)
                if parsed.scheme != "http" or parsed.netloc not in allowed_hosts:
                    raise AppError("Cross-origin requests are not allowed.", 403)
            elif require_origin:
                raise AppError("A same-origin browser request is required.", 403)

        def _read_json(self) -> dict[str, Any]:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                raise AppError("Content-Type must be application/json.", 415)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise AppError("Invalid Content-Length.") from exc
            if length < 1 or length > MAX_REQUEST_BYTES:
                raise AppError("Request body must be between 1 and 16384 bytes.", 413)
            try:
                result = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise AppError("Request body must contain valid JSON.") from exc
            if not isinstance(result, dict):
                raise AppError("Request body must be a JSON object.")
            return result

        def _session_token(self) -> str:
            raw = self.headers.get("Cookie", "")
            if len(raw) > 4096:
                return ""
            cookie = SimpleCookie()
            try:
                cookie.load(raw)
            except CookieError:
                return ""
            return cookie["looprunner_session"].value if "looprunner_session" in cookie else ""

        def _get_orchestrator(self) -> Orchestrator:
            session = accounts.session(self._session_token())
            if session is None:
                raise AppError("Sign in to continue.", 401)
            return accounts.profile(session[0])

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                try:
                    self._check_local_request()
                    if parsed.path == "/api/auth/session":
                        session = accounts.session(self._session_token())
                        self._send_json(
                            {"authenticated": bool(session), "email": session[1] if session else ""}
                        )
                        return
                    self._get_api(parsed.path)
                except AppError as exc:
                    self._send_json({"error": str(exc)}, exc.status)
                except Exception:
                    LOG.exception("Unhandled GET request error")
                    self._send_json({"error": "Internal server error."}, 500)
                return
            self._serve_static(parsed.path)

        def _get_api(self, path: str) -> None:
            orchestrator = self._get_orchestrator()
            if path == "/api/health":
                self._send_json(
                    {
                        "status": "ok",
                        "verifiedSetup": orchestrator.verified_setup(),
                        "jiraConfigured": bool(
                            orchestrator.config.jira_base_url
                            and orchestrator.config.jira_project_key
                            and orchestrator.config.jira_email
                        ),
                        "jiraBaseUrl": orchestrator.config.jira_base_url,
                        "jiraProjectKey": orchestrator.config.jira_project_key,
                        "jiraEmail": orchestrator.config.jira_email,
                        "repoConfigured": orchestrator.config.repo_path.is_dir(),
                        "sourceRepoPath": (
                            str(orchestrator.config.repo_path)
                            if orchestrator.config.repo_path.name != "__set_SOURCE_REPO_PATH__"
                            else ""
                        ),
                        "jenkinsConfigured": orchestrator.jenkins.configured,
                        "jenkinsConnectionConfigured": orchestrator.jenkins.connection_configured,
                        "jenkinsPipelineBuildsConfigured": orchestrator.jenkins.pipeline_builds_configured,
                        "jenkinsBranchBuildsConfigured": orchestrator.jenkins.branch_builds_configured,
                        "jenkinsUrl": orchestrator.config.jenkins_url,
                        "jenkinsJobPath": orchestrator.config.jenkins_multibranch_job_path,
                        "jenkinsPipelineJobPath": orchestrator.config.jenkins_pipeline_job_path,
                        "jenkinsUsername": orchestrator.config.jenkins_username,
                        "supportedAgents": list(AGENTS.keys()),
                    }
                )
            elif path == "/api/jenkins/builds":
                self._send_json({"builds": orchestrator.list_manual_jenkins_builds()})
            elif path == "/api/jenkins/branches":
                self._send_json({"branches": orchestrator.list_jenkins_branches()})
            elif path == "/api/agents":
                self._send_json({"agents": [{"id": key, "name": value} for key, value in AGENTS.items()]})
            elif path == "/api/issues":
                self._send_json(orchestrator.search_issues())
            elif path == "/api/runs":
                self._send_json({"runs": orchestrator.store.list_runs()})
            elif path.startswith("/api/runs/"):
                run_id = path.removeprefix("/api/runs/")
                if not RUN_ID_RE.fullmatch(run_id):
                    raise AppError("Invalid run ID.", 400)
                run = orchestrator.store.get_run(run_id)
                if run is None:
                    raise AppError("Run not found.", 404)
                run = orchestrator.runner.refresh_jenkins_build(run_id)
                if run["status"] in {"completed", "failed", "cancelled"} or (
                    run["status"] == "awaiting_approval"
                    and run.get("revision_count", 0) > 0
                    and run.get("worktree")
                ):
                    run["changes"] = orchestrator.runner.get_change_report(run)
                self._send_json({"run": run})
            else:
                raise AppError("Not found.", 404)

        def do_POST(self) -> None:
            try:
                self._check_local_request(require_origin=True)
                parsed = urlparse(self.path)
                if parsed.path in {"/api/auth/register", "/api/auth/login"}:
                    data = self._read_json()
                    if parsed.path == "/api/auth/register":
                        user_id, email = accounts.register(data.get("email"), data.get("password"))
                    else:
                        user_id, email = accounts.login(data.get("email"), data.get("password"))
                    accounts.logout(self._session_token())
                    token = accounts.new_session(user_id, email)
                    self._send_json(
                        {"email": email},
                        201 if parsed.path.endswith("/register") else 200,
                        f"looprunner_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={accounts.SESSION_SECONDS}",
                    )
                    return
                if parsed.path == "/api/auth/logout":
                    accounts.logout(self._session_token())
                    self._send_json(
                        {"status": "signed out"}, cookie="looprunner_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                    )
                    return
                orchestrator = self._get_orchestrator()
                if parsed.path == "/api/config/reset":
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Reset endpoint does not accept a request body.", 400)
                    orchestrator.reset_configuration()
                    self._send_json({"status": "reset"})
                    return
                if parsed.path == "/api/config/jira":
                    data = self._read_json()
                    base_url = data.get("baseUrl")
                    project_key = data.get("projectKey")
                    email = data.get("email")
                    if not isinstance(base_url, str):
                        raise AppError("Jira base URL must be text.")
                    if not isinstance(project_key, str):
                        raise AppError("Jira project key must be text.")
                    if not isinstance(email, str):
                        raise AppError("Jira account email must be text.")
                    self._send_json(
                        orchestrator.set_jira_configuration(
                            base_url,
                            data.get("apiToken"),
                            project_key,
                            email,
                        )
                    )
                    return
                if parsed.path == "/api/config/jenkins":
                    data = self._read_json()
                    jenkins_url = data.get("url")
                    job_path = data.get("jobPath")
                    pipeline_job_path = data.get("pipelineJobPath", "")
                    username = data.get("username")
                    if not isinstance(jenkins_url, str):
                        raise AppError("Jenkins URL must be text.")
                    if not isinstance(job_path, str):
                        raise AppError("Jenkins multibranch job path must be text.")
                    if not isinstance(pipeline_job_path, str):
                        raise AppError("Jenkins Pipeline job path must be text.")
                    if not isinstance(username, str):
                        raise AppError("Jenkins username must be text.")
                    configuration = orchestrator.set_jenkins_configuration(
                        jenkins_url,
                        job_path,
                        username,
                        data.get("apiToken"),
                        pipeline_job_path,
                        data.get("buildToken"),
                    )
                    self._send_json(configuration)
                    return
                if parsed.path == "/api/config/repository":
                    data = self._read_json()
                    repo_path = data.get("path")
                    if not isinstance(repo_path, str):
                        raise AppError("Local Git repository path must be text.")
                    self._send_json(
                        {"sourceRepoPath": str(orchestrator.set_source_repo_path(repo_path))}
                    )
                    return
                if parsed.path == "/api/issues/search":
                    data = self._read_json()
                    jql = data.get("jql")
                    if not isinstance(jql, str):
                        raise AppError("JQL query must be text.")
                    self._send_json(orchestrator.search_issues(jql))
                    return
                if parsed.path == "/api/runs":
                    run = orchestrator.create_assignment(self._read_json())
                    self._send_json({"run": run}, 201)
                    return
                if parsed.path == "/api/jenkins/builds":
                    data = self._read_json()
                    target = data.get("target")
                    branch = data.get("branch", "")
                    if not isinstance(target, str):
                        raise AppError("Select a Jenkins build target.")
                    if not isinstance(branch, str):
                        raise AppError("Jenkins branch must be text.")
                    build = orchestrator.trigger_manual_jenkins_build(target, branch)
                    self._send_json({"build": build}, 202)
                    return
                prefix = "/api/runs/"
                suffix = "/publish"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Publish endpoint does not accept a request body.", 400)
                    self._send_json(
                        {"run": orchestrator.runner.push_accepted_branch(run_id)},
                        200,
                    )
                    return
                suffix = "/pull-request"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Pull request endpoint does not accept a request body.", 400)
                    self._send_json(
                        {"run": orchestrator.runner.create_github_pull_request(run_id)},
                        200,
                    )
                    return
                suffix = "/jenkins"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Jenkins trigger endpoint does not accept a request body.", 400)
                    self._send_json(
                        {"run": orchestrator.runner.trigger_jenkins_build(run_id)},
                        202,
                    )
                    return
                suffix = "/upload"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Artifact upload endpoint does not accept a request body.", 400)
                    self._send_json(
                        orchestrator.runner.upload_accepted_artifacts(run_id),
                        200,
                    )
                    return
                suffix = "/review"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    data = self._read_json()
                    decision = data.get("decision")
                    if not isinstance(decision, str) or decision not in {"accept", "reopen"}:
                        raise AppError("Review decision must be accept or reopen.")
                    self._send_json(
                        {"run": orchestrator.runner.update_review(run_id, decision)},
                        200,
                    )
                    return
                suffix = "/revise"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    data = self._read_json()
                    feedback = data.get("feedback")
                    if not isinstance(feedback, str):
                        raise AppError("Revision feedback must be text.")
                    self._send_json(
                        {"run": orchestrator.runner.request_revision(run_id, feedback)},
                        202,
                    )
                    return
                suffix = "/approve"
                if parsed.path.startswith(prefix) and parsed.path.endswith(suffix):
                    run_id = parsed.path[len(prefix) : -len(suffix)]
                    if not RUN_ID_RE.fullmatch(run_id):
                        raise AppError("Invalid run ID.", 400)
                    if self.headers.get("Content-Length", "0") not in ("0", ""):
                        raise AppError("Approval endpoint does not accept a request body.", 400)
                    run = orchestrator.runner.approve_and_start(run_id)
                    self._send_json({"run": run}, 202)
                    return
                raise AppError("Not found.", 404)
            except AppError as exc:
                self._send_json({"error": str(exc)}, exc.status)
            except Exception:
                LOG.exception("Unhandled POST request error")
                self._send_json({"error": "Internal server error."}, 500)

        def _serve_static(self, path: str) -> None:
            names = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/index.html": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/jenkins.js": ("jenkins.js", "text/javascript; charset=utf-8"),
                "/styles.css": ("styles.css", "text/css; charset=utf-8"),
            }
            item = names.get(path)
            if item is None:
                self.send_error(404)
                return
            file_path = web_root / item[0]
            try:
                body = file_path.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", item[1])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.info("%s - %s", self.address_string(), fmt % args)

    return Handler
