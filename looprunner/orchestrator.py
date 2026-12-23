# @file      orchestrator.py
# @brief     Coordinates LoopRunner profiles and integrations.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-23
# @version   1.0.0
#
# @details   Manages project configuration, issue assignments, and build state.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

"""LoopRunner orchestrator component."""

from __future__ import annotations

from typing import Any
from pathlib import Path
from dataclasses import replace
import sqlite3
import threading
import time
from .common import (
    AGENTS,
    AppError,
    Config,
    ISSUE_KEY_RE,
    JENKINS_BUILD_KEYRING_SERVICE,
    JENKINS_KEYRING_SERVICE,
    JIRA_KEYRING_SERVICE,
    clear_keyring_service,
    credential_service,
    normalize_api_token,
    normalize_jenkins_base_url,
    normalize_jenkins_job_path,
    normalize_jenkins_username,
    normalize_jira_base_url,
    normalize_jira_email,
    normalize_jira_project_key,
    normalize_source_repo_path,
    store_keyring_secret,
)
from .runner import AgentRunner
from .jenkins import JenkinsClient
from .jira import JiraClient
from .storage import RunStore


class Orchestrator:
    def __init__(self, config: Config) -> None:
        self.store = RunStore(config.state_dir / "runs.sqlite3")
        if self.store.get_setting("configuration_reset") == "1":
            config = replace(
                config, jira_base_url="", jira_project_key="", jira_email="",
                repo_path=Path(__file__).resolve().parent.parent / "__set_SOURCE_REPO_PATH__",
                jenkins_url="", jenkins_multibranch_job_path="",
                jenkins_pipeline_job_path="", jenkins_username="",
                jenkins_build_token_configured=False,
            )
        saved_base_url = self.store.get_setting("jira_base_url")
        if saved_base_url is not None:
            config = replace(config, jira_base_url=normalize_jira_base_url(saved_base_url))
        saved_project_key = self.store.get_setting("jira_project_key")
        if saved_project_key is not None:
            config = replace(
                config,
                jira_project_key=normalize_jira_project_key(saved_project_key),
            )
        saved_email = self.store.get_setting("jira_email")
        if saved_email is not None:
            config = replace(
                config,
                jira_email=normalize_jira_email(saved_email),
            )
        saved_repo_path = self.store.get_setting("source_repo_path")
        if saved_repo_path is not None:
            config = replace(config, repo_path=Path(saved_repo_path).expanduser().resolve())
        saved_jenkins_settings = {
            key: self.store.get_setting(key)
            for key in (
                "jenkins_url",
                "jenkins_job_path",
                "jenkins_pipeline_job_path",
                "jenkins_username",
            )
        }
        saved_jenkins_core = {
            key: saved_jenkins_settings[key]
            for key in ("jenkins_url", "jenkins_job_path", "jenkins_username")
        }
        if any(value is not None for value in saved_jenkins_core.values()):
            if any(value is None for value in saved_jenkins_core.values()):
                raise AppError("Saved Jenkins configuration is incomplete.")
            saved_job_path = saved_jenkins_core["jenkins_job_path"]
            saved_pipeline_path = saved_jenkins_settings["jenkins_pipeline_job_path"] or ""
            config = replace(
                config,
                jenkins_url=normalize_jenkins_base_url(saved_jenkins_core["jenkins_url"]),
                jenkins_multibranch_job_path=(
                    normalize_jenkins_job_path(saved_job_path) if saved_job_path else ""
                ),
                jenkins_pipeline_job_path=(
                    normalize_jenkins_job_path(saved_pipeline_path)
                    if saved_pipeline_path
                    else ""
                ),
                jenkins_username=normalize_jenkins_username(
                    saved_jenkins_core["jenkins_username"]
                ),
            )
        build_token_job = self.store.get_setting("jenkins_build_token_job")
        config = replace(
            config,
            jenkins_build_token_configured=bool(
                config.jenkins_pipeline_job_path
                and build_token_job
                == f"{config.jenkins_url}/{config.jenkins_pipeline_job_path}"
            ),
        )
        self.config = config
        self.jira = JiraClient(config)
        self.jenkins = JenkinsClient(config)
        self.runner = AgentRunner(config, self.jira, self.store, self.jenkins)
        self._jira_config_lock = threading.Lock()
        self._manual_jenkins_refresh_lock = threading.Lock()
        self._manual_jenkins_refresh_times: dict[str, float] = {}

    def search_issues(self, jql: str | None = None) -> dict[str, Any]:
        with self._jira_config_lock:
            issues = self.jira.search_issues(jql)
            runs = self.store.list_runs()
            latest: dict[str, dict[str, Any]] = {}
            for run in runs:
                latest.setdefault(run["issue_key"], run)
            for issue in issues:
                issue["run"] = latest.get(issue["key"])
            return {
                "issues": issues,
                "jql": self.jira.default_jql if jql is None else jql.strip(),
            }

    def set_jira_base_url(self, value: str) -> str:
        return self.set_jira_configuration(value, None)["jiraBaseUrl"]

    def set_jira_configuration(
        self,
        value: str,
        api_token_value: Any = None,
        project_key_value: str | None = None,
        email_value: str | None = None,
    ) -> dict[str, Any]:
        base_url = normalize_jira_base_url(value)
        api_token = normalize_api_token(api_token_value, "Jira")
        project_key = (
            normalize_jira_project_key(project_key_value)
            if project_key_value is not None
            else self.config.jira_project_key
        )
        if not project_key:
            raise AppError("Enter a Jira project key before connecting Jira.", 400)
        email = (
            normalize_jira_email(email_value)
            if email_value is not None
            else self.config.jira_email
        )
        if not email:
            raise AppError("Enter a Jira account email before connecting Jira.", 400)
        with self._jira_config_lock, self.runner._lock:
            if self.store.has_active_runs():
                raise AppError("Cannot change the Jira site while an agent run is active.", 409)
            config = replace(
                self.config,
                jira_base_url=base_url,
                jira_project_key=project_key,
                jira_email=email,
            )
            jira = JiraClient(config)
            jira.validate_credentials(api_token=api_token)
            if api_token is not None:
                store_keyring_secret(
                    credential_service(config, JIRA_KEYRING_SERVICE),
                    config.jira_email,
                    api_token,
                    "LoopRunner Jira token",
                )
                jira._token = api_token
            self.store.set_settings({
                "jira_base_url": base_url,
                "jira_project_key": project_key,
                "jira_email": email,
            })
            self.config = config
            self.jira = jira
            self.runner.config = config
            self.runner.jira = jira
        return {
            "jiraBaseUrl": base_url,
            "jiraProjectKey": project_key,
            "jiraEmail": email,
            "jiraTokenConfigured": True,
        }

    def set_jenkins_configuration(
        self,
        url_value: str,
        job_path_value: str,
        username_value: str,
        api_token_value: Any = None,
        pipeline_job_path_value: str = "",
        build_token_value: Any = None,
    ) -> dict[str, Any]:
        jenkins_url = normalize_jenkins_base_url(url_value)
        if not isinstance(job_path_value, str):
            raise AppError("Jenkins multibranch job path must be text.")
        job_path = normalize_jenkins_job_path(job_path_value) if job_path_value.strip() else ""
        if not isinstance(pipeline_job_path_value, str):
            raise AppError("Jenkins Pipeline job path must be text.")
        pipeline_job_path = (
            normalize_jenkins_job_path(pipeline_job_path_value)
            if pipeline_job_path_value.strip()
            else ""
        )
        username = normalize_jenkins_username(username_value)
        api_token = normalize_api_token(api_token_value, "Jenkins")
        build_token = normalize_api_token(build_token_value, "Jenkins build")
        if build_token is not None and not pipeline_job_path:
            raise AppError("Enter a Jenkins job path before saving a build token.")
        build_token_job = f"{jenkins_url}/{pipeline_job_path}" if pipeline_job_path else ""
        with self._jira_config_lock, self.runner._lock:
            if self.store.has_active_jenkins_builds():
                raise AppError(
                    "Wait for active Jenkins builds to finish before changing Jenkins configuration.",
                    409,
                )
            config = replace(
                self.config,
                jenkins_url=jenkins_url,
                jenkins_multibranch_job_path=job_path,
                jenkins_pipeline_job_path=pipeline_job_path,
                jenkins_username=username,
                jenkins_build_token_configured=bool(
                    build_token is not None
                    or build_token_job
                    and self.store.get_setting("jenkins_build_token_job") == build_token_job
                ),
            )
            jenkins = JenkinsClient(config)
            jenkins.validate_credentials(api_token=api_token)
            if api_token is not None:
                store_keyring_secret(
                    credential_service(config, JENKINS_KEYRING_SERVICE),
                    username,
                    api_token,
                    "LoopRunner Jenkins token",
                )
                jenkins._token = api_token
            if build_token is not None:
                store_keyring_secret(
                    credential_service(config, JENKINS_BUILD_KEYRING_SERVICE),
                    build_token_job,
                    build_token,
                    "LoopRunner Jenkins build token",
                )
            self.store.set_settings(
                {
                    "jenkins_url": jenkins_url,
                    "jenkins_job_path": job_path,
                    "jenkins_pipeline_job_path": pipeline_job_path,
                    "jenkins_username": username,
                    "jenkins_build_token_job": (
                        build_token_job if config.jenkins_build_token_configured else ""
                    ),
                }
            )
            self.config = config
            self.jenkins = jenkins
            self.runner.config = config
            self.runner.jenkins = jenkins
        return {
            "jenkinsUrl": jenkins_url,
            "jenkinsJobPath": job_path,
            "jenkinsPipelineJobPath": pipeline_job_path,
            "jenkinsUsername": username,
            "jenkinsConfigured": self.jenkins.configured,
            "jenkinsPipelineBuildsConfigured": self.jenkins.pipeline_builds_configured,
            "jenkinsBranchBuildsConfigured": self.jenkins.branch_builds_configured,
            "jenkinsBuildTokenConfigured": config.jenkins_build_token_configured,
            "jenkinsTokenConfigured": True,
        }

    def list_manual_jenkins_builds(self) -> list[dict[str, Any]]:
        with self._manual_jenkins_refresh_lock:
            builds = self.store.list_manual_jenkins_builds()
            now = time.monotonic()
            for build in builds:
                if build["status"] not in {"queued", "running"}:
                    continue
                if now - self._manual_jenkins_refresh_times.get(build["id"], 0.0) < 10:
                    continue
                refreshed = self.jenkins.refresh_build(
                    build["queue_url"],
                    None,
                    build.get("build_url", ""),
                )
                self._manual_jenkins_refresh_times[build["id"]] = now
                self.store.update_manual_jenkins_build(
                    build["id"],
                    build_url=refreshed.get("build_url", build.get("build_url", "")),
                    build_number=refreshed.get("build_number", build.get("build_number")),
                    status=refreshed["status"],
                    result=refreshed["result"],
                    actual_commit_sha=refreshed.get(
                        "actual_commit_sha",
                        build.get("actual_commit_sha", ""),
                    ),
                )
            return self.store.list_manual_jenkins_builds()

    def list_jenkins_branches(self) -> list[str]:
        return self.jenkins.list_multibranch_branches()

    def trigger_manual_jenkins_build(
        self,
        target: str,
        branch: str = "",
    ) -> dict[str, Any]:
        if target not in {"pipeline", "branch"}:
            raise AppError("Select either the base Pipeline or a multibranch build.")
        if target == "pipeline" and branch:
            raise AppError("A base Pipeline build does not accept a branch selection.")
        if target == "branch" and not isinstance(branch, str):
            raise AppError("Select a valid Jenkins branch.")

        with self.runner._lock:
            if self.store.has_active_manual_jenkins_build(target, branch):
                raise AppError("A Jenkins build for this selection is already queued or running.", 409)
            if target == "pipeline":
                queue_url = self.jenkins.trigger_pipeline_build()
            else:
                available_branches = self.jenkins.list_multibranch_branches()
                if branch not in available_branches:
                    raise AppError("Select a branch currently available in Jenkins.", 409)
                queue_url = self.jenkins.trigger_branch_build(branch)
            return self.store.create_manual_jenkins_build(target, branch, queue_url)

    def set_source_repo_path(self, value: str) -> Path:
        repo_path = normalize_source_repo_path(value)
        with self.runner._lock:
            if self.config.repo_path.name != "__set_SOURCE_REPO_PATH__":
                self.store.backfill_source_repo_paths(str(self.config.repo_path))
            config = replace(self.config, repo_path=repo_path)
            self.store.set_setting("source_repo_path", str(repo_path))
            self.config = config
            self.runner.config = config
        return repo_path

    def reset_configuration(self) -> None:
        with self._jira_config_lock, self.runner._lock:
            if self.store.has_active_runs() or self.store.has_active_jenkins_builds():
                raise AppError(
                    "Finish or cancel active runs and Jenkins builds before resetting configuration.",
                    409,
                )
            if not self.config.credential_namespace:
                raise AppError("Cannot reset credentials without an account profile.", 500)
            for service in (JIRA_KEYRING_SERVICE, JENKINS_KEYRING_SERVICE, JENKINS_BUILD_KEYRING_SERVICE):
                try:
                    clear_keyring_service(credential_service(self.config, service))
                except AppError as exc:
                    raise AppError(
                        f"{exc} Some credentials may already have been removed; retry the reset.",
                        exc.status,
                    ) from exc
            source_repo_path = (
                str(self.config.repo_path)
                if self.config.repo_path.name != "__set_SOURCE_REPO_PATH__" else ""
            )
            try:
                self.store.reset_configuration(source_repo_path)
            except sqlite3.Error as exc:
                raise AppError(
                    "Could not reset settings after removing credentials; retry the reset.", 500
                ) from exc
            config = replace(
                self.config, jira_base_url="", jira_project_key="", jira_email="",
                repo_path=Path(__file__).resolve().parent.parent / "__set_SOURCE_REPO_PATH__",
                jenkins_url="", jenkins_multibranch_job_path="",
                jenkins_pipeline_job_path="", jenkins_username="",
                jenkins_build_token_configured=False,
            )
            self.config = config
            self.jira = JiraClient(config)
            self.jenkins = JenkinsClient(config)
            self.runner.config = config
            self.runner.jira = self.jira
            self.runner.jenkins = self.jenkins

    def verified_setup(self) -> dict[str, bool]:
        repo = self.store.get_setting("source_repo_path")
        jira = [self.store.get_setting(key) for key in
                ("jira_base_url", "jira_project_key", "jira_email")]
        jenkins = [self.store.get_setting(key) for key in
                   ("jenkins_url", "jenkins_username", "jenkins_pipeline_job_path")]
        return {
            "repository": bool(repo and self.config.repo_path.is_dir()),
            "jira": all(jira),
            "jenkins": all(jenkins),
        }

    def create_assignment(self, data: dict[str, Any]) -> dict[str, Any]:
        issue_key = data.get("issueKey")
        agent = data.get("agent")
        summary = data.get("summary", "")
        include_attachments = data.get("includeAttachments", False)
        if not isinstance(issue_key, str) or not ISSUE_KEY_RE.fullmatch(issue_key):
            raise AppError("A valid Jira issue key is required.")
        if not isinstance(agent, str) or agent not in AGENTS:
            raise AppError("Select a supported agent.")
        if not isinstance(summary, str):
            raise AppError("Issue summary must be text.")
        if not isinstance(include_attachments, bool):
            raise AppError("Attachment sharing selection must be a boolean.")
        with self.runner._lock:
            repo = self.runner._validate_repo()
            return self.store.create_run(
                issue_key,
                summary,
                agent,
                include_attachments,
                self.config.jira_base_url,
                str(repo),
            )
