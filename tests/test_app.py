# @file      test_app.py
# @brief     Tests LoopRunner configuration, integrations, and run workflows.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-21
# @version   1.0.0
#
# @details   Exercises the dashboard's validation, persistence, HTTP API, Git,
#            Jira, Jenkins, and agent orchestration behavior.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

import io
import http.client
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import MagicMock, Mock, patch

from app import (
    AGENTS,
    AccountManager,
    AgentRunner,
    AppError,
    Config,
    JenkinsClient,
    JiraClient,
    Orchestrator,
    RunStore,
    adf_to_text,
    make_handler,
    clear_keyring_service,
    credential_service,
    normalize_jenkins_base_url,
    normalize_jira_base_url,
    normalize_jira_project_key,
    normalize_jira_email,
    normalize_source_repo_path,
)


class AdfToTextTests(unittest.TestCase):
    def test_extracts_nested_text(self):
        document = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "First line"},
                        {"type": "text", "text": " continues"},
                    ],
                },
                {"type": "paragraph", "content": [{"type": "text", "text": "Second line"}]},
            ],
        }
        self.assertIn("First line", adf_to_text(document))
        self.assertIn("Second line", adf_to_text(document))

    def test_ignores_non_document_values(self):
        self.assertEqual("", adf_to_text(None))
        self.assertEqual("plain", adf_to_text("plain"))


class JiraNormalizationTests(unittest.TestCase):
    def test_normalizes_missing_optional_fields(self):
        issue = JiraClient._normalize_issue(
            {
                "key": "BS-3",
                "fields": {
                    "summary": "Loop bound",
                    "status": {"name": "To Do"},
                    "description": None,
                    "attachment": [
                        {
                            "id": "42",
                            "filename": "trace.txt",
                            "content": "https://example.atlassian.net/rest/api/3/attachment/content/42",
                            "mimeType": "text/plain",
                            "size": 6,
                        }
                    ],
                },
            }
        )
        self.assertEqual("BS-3", issue["key"])
        self.assertEqual("Unassigned", issue["assignee"])
        self.assertEqual("", issue["description"])
        self.assertEqual(
            [
                {
                    "id": "42",
                    "filename": "trace.txt",
                    "content": "https://example.atlassian.net/rest/api/3/attachment/content/42",
                    "mimeType": "text/plain",
                    "size": 6,
                }
            ],
            issue["attachments"],
        )


class JiraAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.client = JiraClient(
            Config(
                jira_base_url="https://example.atlassian.net",
                jira_project_key="BS",
                jira_email="user@example.com",
                repo_path=Path("/tmp/repository"),
                base_ref="HEAD",
                state_dir=Path("/tmp/state"),
                worktree_dir=Path("/tmp/worktrees"),
                host="127.0.0.1",
                port=8765,
            )
        )

    def test_authenticates_before_searching_for_issues(self):
        responses = [
            {},
            {
                "issues": [
                    {
                        "key": "BS-3",
                        "fields": {"summary": "Example"},
                    }
                ],
                "isLast": True,
            },
        ]
        with patch.object(self.client, "_request_json", side_effect=responses) as request:
            issues = self.client.search_issues()
        self.assertEqual(["BS-3"], [issue["key"] for issue in issues])
        self.assertEqual(
            ["/rest/api/3/myself", "/rest/api/3/search/jql"],
            [call.args[0] for call in request.call_args_list],
        )
        self.assertEqual(
            'project = "BS" ORDER BY created DESC',
            request.call_args_list[1].args[1]["jql"],
        )

    def test_validates_a_temporary_token_without_loading_it_from_the_keyring(self):
        token = "temporary-jira-api-token"
        with patch.object(self.client, "_request_json", return_value={}) as request:
            self.client.validate_credentials(api_token=token)

        request.assert_called_once_with("/rest/api/3/myself", api_token=token)

    def test_searches_using_custom_jql(self):
        query = 'project = "Bubble Sort" AND status != "Done"'
        with patch.object(
            self.client,
            "_request_json",
            side_effect=[{}, {"issues": [], "isLast": True}],
        ) as request:
            self.client.search_issues(query)
        self.assertEqual(query, request.call_args_list[1].args[1]["jql"])

    def test_rejects_empty_or_oversized_jql_before_request(self):
        with patch.object(self.client, "_request_json") as request:
            with self.assertRaises(AppError):
                self.client.search_issues("  ")
            with self.assertRaises(AppError):
                self.client.search_issues("x" * 4097)
        request.assert_not_called()

    def test_surfaces_authentication_failure_before_issue_search(self):
        with patch.object(
            self.client,
            "_request_json",
            side_effect=AppError("Jira rejected credentials.", 502),
        ) as request:
            with self.assertRaises(AppError):
                self.client.search_issues()
        request.assert_called_once_with("/rest/api/3/myself")

    def test_issue_fetch_includes_attachments_only_when_requested(self):
        response = {
            "key": "BS-3",
            "fields": {"summary": "Example", "description": None, "attachment": []},
        }
        with patch.object(self.client, "_request_json", return_value=response) as request:
            self.client.get_issue("BS-3", include_attachments=True)
        request.assert_called_once_with(
            "/rest/api/3/issue/BS-3",
            {"fields": "summary,description,attachment"},
        )

    def test_downloads_attachment_bytes_to_the_run_input_directory(self):
        payload = b"example attachment"
        self.client._token = "test-token"
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir)
            with patch("looprunner.jira.urlopen", return_value=io.BytesIO(payload)) as open_url:
                paths = self.client.download_attachments(
                    [
                        {
                            "id": "42",
                            "filename": "trace.txt",
                            "content": "https://example.atlassian.net/jira/rest/api/3/attachment/content/42",
                            "mimeType": "text/plain",
                            "size": len(payload),
                        }
                    ],
                    destination,
                )
            self.assertEqual(1, len(paths))
            self.assertEqual(payload, paths[0].read_bytes())

        self.assertEqual(
            "https://example.atlassian.net/jira/rest/api/3/attachment/content/42?redirect=false",
            open_url.call_args.args[0].full_url,
        )
        self.assertEqual("*/*", open_url.call_args.args[0].get_header("Accept"))

    def test_uploads_multiple_artifacts_as_jira_multipart_attachments(self):
        self.client._token = "test-token"
        response_body = json.dumps(
            [
                {
                    "id": "101",
                    "filename": "BS-3-analysis.md",
                    "content": "https://another-site.atlassian.net/rest/api/3/attachment/content/101",
                },
                {
                    "id": "102",
                    "filename": "BS-3-fix.patch",
                    "content": "https://another-site.atlassian.net/rest/api/3/attachment/content/102",
                },
            ]
        ).encode("utf-8")
        artifacts = [
            ("BS-3-analysis.md", "text/markdown", b"# Analysis"),
            ("BS-3-fix.patch", "text/x-diff", b"diff --git a/file b/file"),
        ]

        with patch("looprunner.jira.urlopen", return_value=io.BytesIO(response_body)) as open_url:
            result = self.client.upload_attachments(
                "BS-3",
                artifacts,
                base_url="https://another-site.atlassian.net",
            )

        request = open_url.call_args.args[0]
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(
            "https://another-site.atlassian.net/rest/api/3/issue/BS-3/attachments",
            request.full_url,
        )
        self.assertEqual("POST", request.get_method())
        self.assertEqual("no-check", headers["x-atlassian-token"])
        self.assertIn("multipart/form-data; boundary=", headers["content-type"])
        self.assertIn(b'filename="BS-3-analysis.md"', request.data)
        self.assertIn(b'filename="BS-3-fix.patch"', request.data)
        self.assertEqual(2, len(result))

    def test_adds_jira_comment_with_atlassian_document_body(self):
        self.client._token = "test-token"
        response_body = json.dumps({"id": "12345"}).encode("utf-8")
        body = {
            "type": "doc",
            "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Uploaded"}]}],
        }

        with patch("looprunner.jira.urlopen", return_value=io.BytesIO(response_body)) as open_url:
            result = self.client.add_comment(
                "BS-3",
                body,
                base_url="https://another-site.atlassian.net",
            )

        request = open_url.call_args.args[0]
        self.assertEqual(
            "https://another-site.atlassian.net/rest/api/3/issue/BS-3/comment",
            request.full_url,
        )
        self.assertEqual("POST", request.get_method())
        self.assertEqual(body, json.loads(request.data)["body"])
        self.assertEqual("12345", result["id"])

    def test_attachment_content_url_must_belong_to_the_configured_jira_site(self):
        self.client._token = "test-token"
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch("looprunner.jira.urlopen") as open_url:
                with self.assertRaises(AppError):
                    self.client.download_attachments(
                        [
                            {
                                "id": "42",
                                "filename": "trace.txt",
                                "content": "https://attacker.example/rest/api/3/attachment/content/42",
                                "mimeType": "text/plain",
                                "size": 1,
                            }
                        ],
                        Path(temp_dir),
                    )
        open_url.assert_not_called()


class JenkinsClientTests(unittest.TestCase):
    def setUp(self):
        self.client = JenkinsClient(
            Config(
                jira_base_url="",
                jira_project_key="",
                jira_email="",
                repo_path=Path("/tmp/repository"),
                base_ref="main",
                state_dir=Path("/tmp/state"),
                worktree_dir=Path("/tmp/worktrees"),
                host="127.0.0.1",
                port=8765,
                jenkins_url="https://jenkins.example/ci",
                jenkins_multibranch_job_path="job/folder/job/bubble-sort",
                jenkins_username="tester",
            )
        )

    def test_normalizes_and_rejects_unsafe_jenkins_urls(self):
        self.assertEqual(
            "https://jenkins.example/jenkins",
            normalize_jenkins_base_url("https://jenkins.example/jenkins/"),
        )
        self.assertEqual(
            "http://localhost:8080",
            normalize_jenkins_base_url("http://localhost:8080"),
        )
        for value in (
            "http://jenkins.example",
            "https://user:pass@jenkins.example",
            "https://jenkins.example?token=secret",
        ):
            with self.subTest(value=value), self.assertRaises(AppError):
                normalize_jenkins_base_url(value)

    def test_triggers_the_configured_multibranch_job_for_encoded_branch(self):
        with patch.object(
            self.client,
            "_authorized_request",
            side_effect=[
                (200, {}, b'{"name":"fix/BS-8-agent-a1b2c3d4"}'),
                (201, {"Location": "/ci/queue/item/42/"}, b""),
            ],
        ) as request:
            queue_url = self.client.trigger_branch_build("fix/BS-8-agent-a1b2c3d4")

        self.assertEqual("https://jenkins.example/ci/queue/item/42/", queue_url)
        self.assertIn(
            "/ci/job/folder/job/bubble-sort/job/fix%2FBS-8-agent-a1b2c3d4/api/json",
            request.call_args_list[0].args[0],
        )
        self.assertEqual("POST", request.call_args_list[1].kwargs["method"])

    def test_triggers_the_configured_regular_pipeline_job(self):
        client = JenkinsClient(
            replace(
                self.client.config,
                jenkins_pipeline_job_path="job/folder/job/base-pipeline",
            )
        )
        with patch.object(
            client,
            "_authorized_request",
            side_effect=[
                (200, {}, b'{"name":"base-pipeline","_class":"org.jenkinsci.plugins.workflow.job.WorkflowJob"}'),
                (201, {"Location": "/ci/queue/item/43/"}, b""),
            ],
        ) as request:
            queue_url = client.trigger_pipeline_build()

        self.assertEqual("https://jenkins.example/ci/queue/item/43/", queue_url)
        self.assertIn(
            "/ci/job/folder/job/base-pipeline/api/json",
            request.call_args_list[0].args[0],
        )
        self.assertTrue(request.call_args_list[1].args[0].endswith("/build"))
        self.assertEqual("POST", request.call_args_list[1].kwargs["method"])

    def test_refuses_to_trigger_multibranch_parent_as_base_pipeline(self):
        client = JenkinsClient(
            replace(
                self.client.config,
                jenkins_pipeline_job_path="job/folder/job/project",
            )
        )
        with patch.object(
            client,
            "_authorized_request",
            return_value=(
                200,
                {},
                b'{"name":"project","_class":"org.jenkinsci.plugins.workflow.multibranch.WorkflowMultiBranchProject"}',
            ),
        ) as request:
            with self.assertRaisesRegex(AppError, "not a regular Jenkins Pipeline"):
                client.trigger_pipeline_build()
        request.assert_called_once()

    def test_triggers_freestyle_job_with_encoded_build_token(self):
        client = JenkinsClient(replace(
            self.client.config,
            jenkins_pipeline_job_path="job/team/job/base",
            jenkins_build_token_configured=True,
        ))
        with (
            patch.object(client, "_get_build_token", return_value="token +/="),
            patch.object(
                client,
                "_authorized_request",
                side_effect=[
                    (200, {}, b'{"name":"base","_class":"hudson.model.FreeStyleProject"}'),
                    (201, {"Location": "/ci/queue/item/44/"}, b""),
                ],
            ) as request,
        ):
            result = client.trigger_pipeline_build()

        self.assertEqual("https://jenkins.example/ci/queue/item/44/", result)
        self.assertEqual(
            "https://jenkins.example/ci/job/team/job/base/build?token=token+%2B%2F%3D",
            request.call_args_list[1].args[0],
        )
        self.assertEqual("POST", request.call_args_list[1].kwargs["method"])

    def test_lists_available_multibranch_jobs(self):
        with patch.object(
            self.client,
            "_get_json",
            return_value={"jobs": [{"name": "fix/BS-8"}, {"name": "main"}]},
        ) as get_json:
            branches = self.client.list_multibranch_branches()

        self.assertEqual(["fix/BS-8", "main"], branches)
        self.assertIn(
            "/ci/job/folder/job/bubble-sort/api/json?tree=jobs[name]",
            get_json.call_args.args[0],
        )

    def test_uses_keyring_token_only_in_jenkins_authorization_header(self):
        response = MagicMock()
        response.status = 200
        response.headers = {}
        response.read.return_value = b"{}"
        response.__enter__.return_value = response
        with (
            patch.object(self.client, "_get_token", return_value="not-a-real-token"),
            patch("looprunner.jenkins.urlopen", return_value=response) as open_url,
        ):
            self.client._authorized_request("https://jenkins.example/ci/api/json")

        request = open_url.call_args.args[0]
        self.assertTrue(request.get_header("Authorization").startswith("Basic "))
        self.assertNotIn("not-a-real-token", request.full_url)

    def test_refreshes_queue_into_exact_completed_build_result(self):
        expected_commit_sha = "a" * 40
        with patch.object(
            self.client,
            "_get_json",
            side_effect=[
                {
                    "executable": {
                        "number": 17,
                        "url": "https://jenkins.example/ci/job/fix/17/",
                    }
                },
                {
                    "number": 17,
                    "url": "https://jenkins.example/ci/job/fix/17/",
                    "building": False,
                    "result": "SUCCESS",
                    "actions": [
                        {"lastBuiltRevision": {"SHA1": expected_commit_sha}}
                    ],
                },
            ],
        ) as get_json:
            result = self.client.refresh_build(
                "https://jenkins.example/ci/queue/item/42/",
                expected_commit_sha,
            )

        self.assertEqual(
            {
                "status": "completed",
                "result": "SUCCESS",
                "build_url": "https://jenkins.example/ci/job/fix/17/",
                "build_number": 17,
                "actual_commit_sha": expected_commit_sha,
            },
            result,
        )
        self.assertEqual(2, get_json.call_count)

    def test_rejects_success_for_a_different_commit(self):
        expected_commit_sha = "a" * 40
        actual_commit_sha = "b" * 40
        with patch.object(
            self.client,
            "_get_json",
            return_value={
                "number": 17,
                "url": "https://jenkins.example/ci/job/fix/17/",
                "building": False,
                "result": "SUCCESS",
                "actions": [{"lastBuiltRevision": {"SHA1": actual_commit_sha}}],
            },
        ):
            result = self.client.refresh_build(
                "https://jenkins.example/ci/queue/item/42/",
                expected_commit_sha,
                "https://jenkins.example/ci/job/fix/17/",
            )

        self.assertEqual("failed", result["status"])
        self.assertEqual("COMMIT_MISMATCH", result["result"])
        self.assertEqual(actual_commit_sha, result["actual_commit_sha"])

    def test_does_not_accept_success_without_scm_revision_metadata(self):
        with patch.object(
            self.client,
            "_get_json",
            return_value={
                "number": 17,
                "url": "https://jenkins.example/ci/job/fix/17/",
                "building": False,
                "result": "SUCCESS",
                "actions": [],
            },
        ):
            result = self.client.refresh_build(
                "https://jenkins.example/ci/queue/item/42/",
                "a" * 40,
                "https://jenkins.example/ci/job/fix/17/",
            )

        self.assertEqual("failed", result["status"])
        self.assertEqual("COMMIT_UNVERIFIED", result["result"])
        self.assertEqual("", result["actual_commit_sha"])

    def test_reports_regular_pipeline_success_without_run_commit_metadata(self):
        with patch.object(
            self.client,
            "_get_json",
            return_value={
                "number": 17,
                "url": "https://jenkins.example/ci/job/base/17/",
                "building": False,
                "result": "SUCCESS",
                "actions": [],
            },
        ):
            result = self.client.refresh_build(
                "https://jenkins.example/ci/queue/item/42/",
                None,
                "https://jenkins.example/ci/job/base/17/",
            )

        self.assertEqual("completed", result["status"])
        self.assertEqual("SUCCESS", result["result"])
        self.assertEqual("", result["actual_commit_sha"])

    def test_rejects_a_jenkins_redirect_outside_the_configured_server(self):
        with self.assertRaisesRegex(AppError, "outside the configured server"):
            self.client._validate_server_url("https://attacker.example/queue/item/1/")

    def test_validates_credentials_with_a_read_only_job_request(self):
        token = "temporary-jenkins-api-token"
        with patch.object(
            self.client,
            "_authorized_request",
            return_value=(200, {}, b'{"name":"bubble-sort","url":"https://jenkins.example/ci/job/folder/job/bubble-sort/"}'),
        ) as request:
            self.client.validate_credentials(api_token=token)

        request.assert_called_once()
        self.assertIn(
            "/ci/job/folder/job/bubble-sort/api/json?tree=name,url",
            request.call_args.args[0],
        )
        self.assertEqual(token, request.call_args.kwargs["api_token"])

    def test_validates_jenkins_identity_when_no_job_path_is_configured(self):
        token = "temporary-jenkins-api-token"
        self.client.config = replace(
            self.client.config,
            jenkins_multibranch_job_path="",
        )
        with patch.object(
            self.client,
            "_authorized_request",
            return_value=(
                200,
                {},
                b'{"name":"tester","authenticated":true}',
            ),
        ) as request:
            self.client.validate_credentials(api_token=token)

        self.assertEqual(
            "https://jenkins.example/ci/whoAmI/api/json?tree=name,authenticated",
            request.call_args.args[0],
        )
        self.assertEqual(token, request.call_args.kwargs["api_token"])

    def test_explains_unauthorized_and_forbidden_responses_separately(self):
        cases = (
            (401, "username and API token"),
            (403, "permission to read"),
        )
        for status, message in cases:
            with self.subTest(status=status):
                with (
                    patch.object(self.client, "_get_token", return_value="not-a-real-token"),
                    patch(
                        "looprunner.jenkins.urlopen",
                        side_effect=HTTPError(
                            "https://jenkins.example/ci/api/json",
                            status,
                            "denied",
                            {},
                            io.BytesIO(),
                        ),
                    ),
                    self.assertRaisesRegex(AppError, message),
                ):
                    self.client._authorized_request(
                        "https://jenkins.example/ci/api/json"
                    )


class JiraUrlConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        repository = Path(self.temp_dir.name) / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        self.config = Config(
            jira_base_url="https://old-site.atlassian.net",
            jira_project_key="BS",
            jira_email="user@example.com",
            repo_path=repository,
            base_ref="HEAD",
            state_dir=Path(self.temp_dir.name) / "state",
            worktree_dir=Path(self.temp_dir.name) / "worktrees",
            host="127.0.0.1",
            port=8765,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_normalizes_and_restricts_jira_site_urls(self):
        self.assertEqual(
            "https://example.atlassian.net",
            normalize_jira_base_url(" https://Example.atlassian.net/ "),
        )
        for value in (
            "http://example.atlassian.net",
            "https://example.com",
            "https://example.atlassian.net/jira",
            "https://user:pass@example.atlassian.net",
            "https://example.atlassian.net?redirect=other",
        ):
            with self.subTest(value=value), self.assertRaises(AppError):
                normalize_jira_base_url(value)

    def test_normalizes_and_restricts_jira_project_keys(self):
        self.assertEqual("BS", normalize_jira_project_key(" bs "))
        for value in ("", "1BS", "BS-1", "B S", "BS_1"):
            with self.subTest(value=value), self.assertRaises(AppError):
                normalize_jira_project_key(value)

    def test_normalizes_and_restricts_jira_account_emails(self):
        self.assertEqual(
            "dipesh.karmakar@gmail.com",
            normalize_jira_email(" Dipesh.Karmakar@gmail.com "),
        )
        for value in ("", "dipesh", "dipesh@localhost", "dipesh@site"):
            with self.subTest(value=value), self.assertRaises(AppError):
                normalize_jira_email(value)

    def test_verifies_and_persists_site_url_for_next_launch(self):
        orchestrator = Orchestrator(self.config)
        with patch.object(JiraClient, "_request_json", return_value={}) as request:
            saved_url = orchestrator.set_jira_base_url(
                "https://new-site.atlassian.net/"
            )
        self.assertEqual("https://new-site.atlassian.net", saved_url)
        self.assertEqual(saved_url, orchestrator.store.get_setting("jira_base_url"))
        request.assert_called_once_with("/rest/api/3/myself")

        restarted = Orchestrator(self.config)
        self.assertEqual(saved_url, restarted.config.jira_base_url)

    def test_persists_project_key_for_next_launch(self):
        orchestrator = Orchestrator(self.config)
        with patch.object(JiraClient, "_request_json", return_value={}):
            result = orchestrator.set_jira_configuration(
                "https://old-site.atlassian.net",
                None,
                "bs",
                "dipesh.karmakar@gmail.com",
            )

        self.assertEqual("BS", result["jiraProjectKey"])
        self.assertEqual(
            "BS",
            orchestrator.store.get_setting("jira_project_key"),
        )
        self.assertEqual(
            "dipesh.karmakar@gmail.com",
            orchestrator.store.get_setting("jira_email"),
        )
        restarted = Orchestrator(self.config)
        self.assertEqual("BS", restarted.config.jira_project_key)

    def test_does_not_save_site_when_authentication_fails(self):
        orchestrator = Orchestrator(self.config)
        with patch.object(
            JiraClient,
            "_request_json",
            side_effect=AppError("Jira rejected credentials.", 502),
        ):
            with self.assertRaises(AppError):
                orchestrator.set_jira_base_url("https://new-site.atlassian.net")
        self.assertIsNone(orchestrator.store.get_setting("jira_base_url"))
        self.assertEqual("https://old-site.atlassian.net", orchestrator.config.jira_base_url)

    def test_verifies_and_stores_a_replacement_token_only_in_the_keyring(self):
        token = "temporary-jira-api-token"
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(JiraClient, "_request_json", return_value={}) as request,
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            result = orchestrator.set_jira_configuration(
                "https://new-site.atlassian.net",
                token,
            )

        request.assert_called_once_with("/rest/api/3/myself", api_token=token)
        store_secret.assert_called_once_with(
            "project-dev-orchestrator",
            "user@example.com",
            token,
            "LoopRunner Jira token",
        )
        self.assertEqual("https://new-site.atlassian.net", result["jiraBaseUrl"])
        self.assertNotIn(token, json.dumps(result))
        with sqlite3.connect(orchestrator.store.database_path) as connection:
            values = connection.execute("SELECT value FROM settings").fetchall()
        self.assertNotIn(token, [value[0] for value in values])

    def test_does_not_store_a_token_when_jira_verification_fails(self):
        token = "temporary-jira-api-token"
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(
                JiraClient,
                "_request_json",
                side_effect=AppError("Jira rejected credentials.", 502),
            ),
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            with self.assertRaises(AppError):
                orchestrator.set_jira_configuration(
                    "https://new-site.atlassian.net",
                    token,
                )

        store_secret.assert_not_called()
        self.assertIsNone(orchestrator.store.get_setting("jira_base_url"))

    def test_saves_and_reloads_a_verified_source_repository(self):
        repository = Path(self.temp_dir.name) / "checkout"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        orchestrator = Orchestrator(self.config)

        saved_path = orchestrator.set_source_repo_path(str(repository))

        self.assertEqual(repository.resolve(), saved_path)
        self.assertEqual(str(repository.resolve()), orchestrator.store.get_setting("source_repo_path"))
        restarted = Orchestrator(self.config)
        self.assertEqual(repository.resolve(), restarted.config.repo_path)

    def test_setup_completion_requires_saved_verified_settings_and_normal_job(self):
        orchestrator = Orchestrator(self.config)
        self.assertEqual(
            {"repository": False, "jira": False, "jenkins": False},
            orchestrator.verified_setup(),
        )
        orchestrator.set_source_repo_path(str(self.config.repo_path))
        with patch.object(JiraClient, "validate_credentials"):
            orchestrator.set_jira_configuration(
                self.config.jira_base_url, None,
                self.config.jira_project_key, self.config.jira_email,
            )
        with patch.object(JenkinsClient, "validate_credentials"):
            orchestrator.set_jenkins_configuration(
                "https://jenkins.example", "job/branches", "tester",
            )
        self.assertEqual(
            {"repository": True, "jira": True, "jenkins": False},
            orchestrator.verified_setup(),
        )
        with patch.object(JenkinsClient, "validate_credentials"):
            orchestrator.set_jenkins_configuration(
                "https://jenkins.example", "job/branches", "tester",
                pipeline_job_path_value="job/normal",
            )
        self.assertEqual(
            {"repository": True, "jira": True, "jenkins": True},
            Orchestrator(self.config).verified_setup(),
        )

    def test_source_repository_path_must_be_an_absolute_git_checkout(self):
        with self.assertRaisesRegex(AppError, "absolute path"):
            normalize_source_repo_path("relative/repository")
        with self.assertRaisesRegex(AppError, "invalid character"):
            normalize_source_repo_path("/tmp/\0repository")
        with self.assertRaisesRegex(AppError, "valid Git repository"):
            normalize_source_repo_path(self.temp_dir.name)

    def test_each_run_keeps_the_repository_path_captured_at_assignment(self):
        first_repo = Path(self.temp_dir.name) / "first"
        second_repo = Path(self.temp_dir.name) / "second"
        for repository in (first_repo, second_repo):
            repository.mkdir()
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
        config = replace(self.config, repo_path=first_repo)
        orchestrator = Orchestrator(config)

        first_run = orchestrator.create_assignment(
            {"issueKey": "BS-20", "summary": "First", "agent": "github-copilot"}
        )
        orchestrator.set_source_repo_path(str(second_repo))
        second_run = orchestrator.create_assignment(
            {"issueKey": "BS-21", "summary": "Second", "agent": "github-copilot"}
        )

        self.assertEqual(str(first_repo), first_run["source_repo_path"])
        self.assertEqual(str(second_repo.resolve()), second_run["source_repo_path"])

    def test_existing_runs_keep_the_repository_configured_before_the_path_change(self):
        second_repo = Path(self.temp_dir.name) / "next-checkout"
        second_repo.mkdir()
        subprocess.run(["git", "init", "-q", str(second_repo)], check=True)
        orchestrator = Orchestrator(self.config)
        legacy_run = orchestrator.store.create_run(
            "BS-22", "Legacy run", "github-copilot"
        )

        orchestrator.set_source_repo_path(str(second_repo))

        self.assertEqual(str(self.config.repo_path), orchestrator.store.get_run(legacy_run["id"])["source_repo_path"])

    def test_assignment_persists_the_attachment_radio_selection(self):
        orchestrator = Orchestrator(self.config)
        run = orchestrator.create_assignment(
            {
                "issueKey": "BS-10",
                "summary": "Example",
                "agent": "github-copilot",
                "includeAttachments": True,
            }
        )
        self.assertEqual(1, run["include_attachments"])
        self.assertEqual(self.config.jira_base_url, run["jira_base_url"])

        with self.assertRaises(AppError):
            orchestrator.create_assignment(
                {
                    "issueKey": "BS-11",
                    "summary": "Example",
                    "agent": "github-copilot",
                    "includeAttachments": "yes",
                }
            )


class JenkinsConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config = Config(
            jira_base_url="",
            jira_project_key="",
            jira_email="",
            repo_path=Path(self.temp_dir.name) / "repository",
            base_ref="HEAD",
            state_dir=Path(self.temp_dir.name) / "state",
            worktree_dir=Path(self.temp_dir.name) / "worktrees",
            host="127.0.0.1",
            port=8765,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_verifies_and_persists_jenkins_settings_without_persisting_the_token(self):
        token = "temporary-jenkins-api-token"
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(JenkinsClient, "validate_credentials") as validate,
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            result = orchestrator.set_jenkins_configuration(
                "https://jenkins.example/ci/",
                "job/team/job/project",
                "jenkins-user",
                token,
                "job/team/job/base-pipeline",
            )

        validate.assert_called_once_with(api_token=token)
        store_secret.assert_called_once_with(
            "project-dev-orchestrator-jenkins",
            "jenkins-user",
            token,
            "LoopRunner Jenkins token",
        )
        self.assertEqual("https://jenkins.example/ci", result["jenkinsUrl"])
        self.assertEqual("job/team/job/project", result["jenkinsJobPath"])
        self.assertEqual("job/team/job/base-pipeline", result["jenkinsPipelineJobPath"])
        self.assertEqual("jenkins-user", result["jenkinsUsername"])
        self.assertNotIn(token, json.dumps(result))
        with sqlite3.connect(orchestrator.store.database_path) as connection:
            values = connection.execute("SELECT value FROM settings").fetchall()
        self.assertNotIn(token, [value[0] for value in values])

        restarted = Orchestrator(self.config)
        self.assertEqual("https://jenkins.example/ci", restarted.config.jenkins_url)
        self.assertEqual("job/team/job/project", restarted.config.jenkins_multibranch_job_path)
        self.assertEqual("job/team/job/base-pipeline", restarted.config.jenkins_pipeline_job_path)
        self.assertEqual("jenkins-user", restarted.config.jenkins_username)

    def test_build_token_is_job_scoped_and_only_stored_in_keyring(self):
        token = "test-build-token"
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(JenkinsClient, "validate_credentials"),
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            result = orchestrator.set_jenkins_configuration(
                "https://jenkins.example", "", "tester", None,
                "job/base", token,
            )

        store_secret.assert_called_once_with(
            "project-dev-orchestrator-jenkins-build",
            "https://jenkins.example/job/base",
            token,
            "LoopRunner Jenkins build token",
        )
        self.assertTrue(result["jenkinsBuildTokenConfigured"])
        self.assertNotIn(token, json.dumps(result))
        with sqlite3.connect(orchestrator.store.database_path) as connection:
            values = connection.execute("SELECT value FROM settings").fetchall()
        self.assertNotIn(token, [value[0] for value in values])
        self.assertTrue(Orchestrator(self.config).config.jenkins_build_token_configured)

        with patch.object(JenkinsClient, "validate_credentials"):
            orchestrator.set_jenkins_configuration(
                "https://jenkins.example", "", "tester", None, "job/other",
            )
        self.assertFalse(orchestrator.config.jenkins_build_token_configured)

    def test_does_not_save_jenkins_settings_when_credential_verification_fails(self):
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(
                JenkinsClient,
                "validate_credentials",
                side_effect=AppError("Jenkins rejected credentials.", 502),
            ),
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            with self.assertRaises(AppError):
                orchestrator.set_jenkins_configuration(
                    "https://jenkins.example",
                    "job/team/job/project",
                    "jenkins-user",
                    "temporary-jenkins-api-token",
                )

        store_secret.assert_not_called()
        self.assertIsNone(orchestrator.store.get_setting("jenkins_url"))
        self.assertEqual("", orchestrator.config.jenkins_url)

    def test_saves_jenkins_connection_before_a_multibranch_job_exists(self):
        token = "temporary-jenkins-api-token"
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(JenkinsClient, "validate_credentials") as validate,
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            result = orchestrator.set_jenkins_configuration(
                "https://jenkins.example",
                "",
                "jenkins-user",
                token,
            )

        validate.assert_called_once_with(api_token=token)
        store_secret.assert_called_once()
        self.assertEqual("", result["jenkinsJobPath"])
        self.assertFalse(result["jenkinsConfigured"])
        restarted = Orchestrator(self.config)
        self.assertEqual("https://jenkins.example", restarted.config.jenkins_url)
        self.assertEqual("", restarted.config.jenkins_multibranch_job_path)
        self.assertTrue(restarted.jenkins.connection_configured)
        self.assertFalse(restarted.jenkins.configured)

    def test_blocks_jenkins_settings_changes_while_a_build_is_active(self):
        orchestrator = Orchestrator(self.config)
        with (
            patch.object(orchestrator.store, "has_active_jenkins_builds", return_value=True),
            patch.object(JenkinsClient, "validate_credentials") as validate,
        ):
            with self.assertRaisesRegex(AppError, "active Jenkins builds"):
                orchestrator.set_jenkins_configuration(
                    "https://jenkins.example",
                    "job/team/job/project",
                    "jenkins-user",
                    "temporary-jenkins-api-token",
                )

        validate.assert_not_called()

    def test_triggers_base_and_selected_branch_builds_and_tracks_status(self):
        config = replace(
            self.config,
            jenkins_url="https://jenkins.example",
            jenkins_multibranch_job_path="job/team/job/project",
            jenkins_pipeline_job_path="job/team/job/base-pipeline",
            jenkins_username="jenkins-user",
        )
        orchestrator = Orchestrator(config)
        with (
            patch.object(
                orchestrator.jenkins,
                "trigger_pipeline_build",
                return_value="https://jenkins.example/queue/item/1/",
            ),
            patch.object(
                orchestrator.jenkins,
                "list_multibranch_branches",
                return_value=["main", "release"],
            ),
            patch.object(
                orchestrator.jenkins,
                "trigger_branch_build",
                return_value="https://jenkins.example/queue/item/2/",
            ) as trigger_branch,
        ):
            base_build = orchestrator.trigger_manual_jenkins_build("pipeline")
            branch_build = orchestrator.trigger_manual_jenkins_build("branch", "release")
            with self.assertRaisesRegex(AppError, "already queued or running"):
                orchestrator.trigger_manual_jenkins_build("branch", "release")

        self.assertEqual("pipeline", base_build["target"])
        self.assertEqual("branch", branch_build["target"])
        self.assertEqual("release", branch_build["branch"])
        trigger_branch.assert_called_once_with("release")
        self.assertTrue(orchestrator.store.has_active_jenkins_builds())

        with patch.object(
            orchestrator.jenkins,
            "refresh_build",
            return_value={
                "status": "completed",
                "result": "SUCCESS",
                "build_url": "https://jenkins.example/job/build/1/",
                "build_number": 1,
                "actual_commit_sha": "",
            },
        ) as refresh:
            builds = orchestrator.list_manual_jenkins_builds()

        self.assertEqual(2, refresh.call_count)
        self.assertTrue(all(build["status"] == "completed" for build in builds))
        self.assertFalse(orchestrator.store.has_active_jenkins_builds())


class HttpResponseTests(unittest.TestCase):
    def test_serves_jenkins_module_without_exposing_other_files(self):
        with tempfile.TemporaryDirectory() as directory:
            web_root = Path(directory)
            (web_root / "jenkins.js").write_text("export const ready = true;")
            handler = object.__new__(make_handler(None, web_root, 8765))
            handler.send_response = Mock()
            handler.send_header = Mock()
            handler.end_headers = Mock()
            handler.send_error = Mock()
            handler.wfile = io.BytesIO()

            handler._serve_static("/jenkins.js")

            handler.send_response.assert_called_once_with(200)
            handler.send_header.assert_any_call("Content-Type", "text/javascript; charset=utf-8")
            self.assertEqual(b"export const ready = true;", handler.wfile.getvalue())
            handler._serve_static("/../app.py")
            handler.send_error.assert_called_once_with(404)

    def account_manager(self, orchestrator):
        accounts = Mock()
        accounts.session.return_value = ("user-id", "user@example.com")
        accounts.profile.return_value = orchestrator
        return accounts

    def test_ignores_client_disconnect_while_sending_json(self):
        handler_type = make_handler(None, Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError()

        handler._send_json({"status": "ok"})

        handler.send_response.assert_called_once_with(200)
        handler.end_headers.assert_called_once()

    def test_revision_endpoint_forwards_feedback_to_the_runner(self):
        run_id = "a" * 32
        orchestrator = Mock()
        orchestrator.runner.request_revision.return_value = {
            "id": run_id,
            "status": "awaiting_approval",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/revise"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(b'{"feedback":"Please revise"}'))
        handler.rfile = io.BytesIO(b'{"feedback":"Please revise"}')
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.request_revision.assert_called_once_with(
            run_id,
            "Please revise",
        )
        handler.send_response.assert_called_once_with(202)
        self.assertIn(b'"status": "awaiting_approval"', handler.wfile.getvalue())

    def test_repository_config_endpoint_saves_the_local_path(self):
        orchestrator = Mock()
        orchestrator.set_source_repo_path.return_value = Path("/tmp/local-checkout")
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = "/api/config/repository"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        body = b'{"path":"/tmp/local-checkout"}'
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.set_source_repo_path.assert_called_once_with("/tmp/local-checkout")
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b"/tmp/local-checkout", handler.wfile.getvalue())

    def test_jira_config_endpoint_does_not_echo_the_api_token(self):
        token = "temporary-jira-api-token"
        orchestrator = Mock()
        orchestrator.set_jira_configuration.return_value = {
            "jiraBaseUrl": "https://example.atlassian.net",
            "jiraTokenConfigured": True,
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = "/api/config/jira"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        body = json.dumps(
            {
                "baseUrl": "https://example.atlassian.net",
                "projectKey": "BS",
                "email": "dipesh.karmakar@gmail.com",
                "apiToken": token,
            }
        ).encode("utf-8")
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.set_jira_configuration.assert_called_once_with(
            "https://example.atlassian.net",
            token,
            "BS",
            "dipesh.karmakar@gmail.com",
        )
        self.assertNotIn(token.encode("utf-8"), handler.wfile.getvalue())

    def test_jenkins_config_endpoint_does_not_echo_the_api_token(self):
        token = "temporary-jenkins-api-token"
        build_token = "temporary-jenkins-build-token"
        orchestrator = Mock()
        orchestrator.set_jenkins_configuration.return_value = {
            "jenkinsUrl": "https://jenkins.example",
            "jenkinsJobPath": "",
            "jenkinsUsername": "jenkins-user",
            "jenkinsConfigured": False,
            "jenkinsTokenConfigured": True,
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = "/api/config/jenkins"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        body = json.dumps(
            {
                "url": "https://jenkins.example",
                "jobPath": "",
                "username": "jenkins-user",
                "apiToken": token,
                "buildToken": build_token,
            }
        ).encode("utf-8")
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.set_jenkins_configuration.assert_called_once_with(
            "https://jenkins.example",
            "",
            "jenkins-user",
            token,
            "",
            build_token,
        )
        self.assertNotIn(token.encode("utf-8"), handler.wfile.getvalue())
        self.assertNotIn(build_token.encode("utf-8"), handler.wfile.getvalue())

    def test_review_endpoint_forwards_accept_decision_to_the_runner(self):
        run_id = "b" * 32
        orchestrator = Mock()
        orchestrator.runner.update_review.return_value = {
            "id": run_id,
            "status": "completed",
            "review_status": "accepted",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/review"
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(b'{"decision":"accept"}'))
        handler.rfile = io.BytesIO(b'{"decision":"accept"}')
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.update_review.assert_called_once_with(run_id, "accept")
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b'"review_status": "accepted"', handler.wfile.getvalue())

    def test_artifact_upload_endpoint_forwards_run_id_to_the_runner(self):
        run_id = "c" * 32
        orchestrator = Mock()
        orchestrator.runner.upload_accepted_artifacts.return_value = {
            "run": {"id": run_id},
            "uploaded_files": [
                "BS-3-analysis-r0-v2.md",
                "BS-3-test-results-r0-v2.txt",
                "BS-3-fix-r0-v2.patch",
            ],
            "comment_id": "12345",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/upload"
        handler.headers = Message()
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.upload_accepted_artifacts.assert_called_once_with(run_id)
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b'"uploaded_files"', handler.wfile.getvalue())

    def test_publish_endpoint_pushes_the_accepted_branch(self):
        run_id = "d" * 32
        orchestrator = Mock()
        orchestrator.runner.push_accepted_branch.return_value = {
            "id": run_id,
            "github_commit_sha": "a" * 40,
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/publish"
        handler.headers = Message()
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.push_accepted_branch.assert_called_once_with(run_id)
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b'"github_commit_sha"', handler.wfile.getvalue())

    def test_pull_request_endpoint_forwards_run_id_to_the_runner(self):
        run_id = "f" * 32
        orchestrator = Mock()
        orchestrator.runner.create_github_pull_request.return_value = {
            "id": run_id,
            "github_pr_url": "https://github.com/example/repo/pull/42",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/pull-request"
        handler.headers = Message()
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.create_github_pull_request.assert_called_once_with(run_id)
        handler.send_response.assert_called_once_with(200)
        self.assertIn(b"github.com/example/repo/pull/42", handler.wfile.getvalue())

    def test_jenkins_endpoint_forwards_run_id_to_the_runner(self):
        run_id = "e" * 32
        orchestrator = Mock()
        orchestrator.runner.trigger_jenkins_build.return_value = {
            "id": run_id,
            "jenkins_status": "queued",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = f"/api/runs/{run_id}/jenkins"
        handler.headers = Message()
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.runner.trigger_jenkins_build.assert_called_once_with(run_id)
        handler.send_response.assert_called_once_with(202)
        self.assertIn(b'"jenkins_status": "queued"', handler.wfile.getvalue())

    def test_manual_jenkins_endpoint_forwards_build_target_and_branch(self):
        orchestrator = Mock()
        orchestrator.trigger_manual_jenkins_build.return_value = {
            "id": "manual-build-id",
            "target": "branch",
            "branch": "release",
            "status": "queued",
        }
        handler_type = make_handler(self.account_manager(orchestrator), Path("/tmp/web"), 8765)
        handler = object.__new__(handler_type)
        handler.path = "/api/jenkins/builds"
        body = json.dumps({"target": "branch", "branch": "release"}).encode("utf-8")
        handler.headers = Message()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler._check_local_request = Mock()

        handler.do_POST()

        orchestrator.trigger_manual_jenkins_build.assert_called_once_with("branch", "release")
        handler.send_response.assert_called_once_with(202)
        self.assertIn(b'"status": "queued"', handler.wfile.getvalue())


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.config = Config(
            jira_base_url="https://existing.atlassian.net",
            jira_project_key="OLD",
            jira_email="old@example.com",
            repo_path=root,
            base_ref="HEAD",
            state_dir=root / "state",
            worktree_dir=root / "worktrees",
            host="127.0.0.1",
            port=8765,
        )
        self.accounts = AccountManager(self.config)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = make_handler(
            self.accounts, Path(__file__).resolve().parents[1] / "web", self.port
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp_dir.cleanup()

    def request(self, method, path, body=None, cookie=None, origin=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            body = json.dumps(body)
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), json.loads(response.read())
        connection.close()
        return result

    def register(self, email):
        status, headers, body = self.request(
            "POST", "/api/auth/register",
            {"email": email, "password": "example-password"},
        )
        self.assertEqual(201, status)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        return headers["Set-Cookie"].split(";", 1)[0], body

    def test_registration_login_and_logout_protect_apis(self):
        self.assertEqual(401, self.request("GET", "/api/health")[0])
        self.assertEqual(
            401, self.request("POST", "/api/config/repository", {"path": "/tmp"})[0]
        )
        self.assertEqual(
            403,
            self.request("POST", "/api/auth/register", {}, origin=False)[0],
        )
        cookie, body = self.register("Person@Example.com")
        self.assertEqual("person@example.com", body["email"])
        self.assertEqual(200, self.request("GET", "/api/health", cookie=cookie)[0])
        self.assertEqual(
            409,
            self.request(
                "POST", "/api/auth/register",
                {"email": "person@example.com", "password": "example-password"},
            )[0],
        )
        self.assertEqual(
            401,
            self.request(
                "POST", "/api/auth/login",
                {"email": "person@example.com", "password": "incorrect"},
            )[0],
        )
        self.assertEqual(
            400,
            self.request(
                "POST", "/api/auth/register",
                {"email": "new@example.com", "password": "short"},
            )[0],
        )
        self.assertEqual(200, self.request("POST", "/api/auth/logout", cookie=cookie)[0])
        self.assertEqual(401, self.request("GET", "/api/health", cookie=cookie)[0])
        status, headers, _ = self.request(
            "POST", "/api/auth/login",
            {"email": "person@example.com", "password": "example-password"},
        )
        self.assertEqual(200, status)
        self.assertEqual(200, self.request("GET", "/api/health", cookie=headers["Set-Cookie"].split(";", 1)[0])[0])
        with sqlite3.connect(self.accounts.database_path) as connection:
            salt, password_hash = connection.execute(
                "SELECT salt, password_hash FROM accounts"
            ).fetchone()
        self.assertNotIn(b"example-password", salt + password_hash)
        self.assertEqual(0o600, self.accounts.database_path.stat().st_mode & 0o777)
        self.assertEqual("person@example.com", AccountManager(self.config).login(
            "person@example.com", "example-password"
        )[1])

    def test_profiles_isolate_settings_runs_and_keyring_names(self):
        legacy = RunStore(self.config.state_dir / "runs.sqlite3")
        legacy.set_setting("test_setting", "legacy")
        first_cookie, _ = self.register("first@example.com")
        second_cookie, _ = self.register("second@example.com")
        first = self.accounts.session(first_cookie.split("=", 1)[1])[0]
        second = self.accounts.session(second_cookie.split("=", 1)[1])[0]
        first_profile = self.accounts.profile(first)
        second_profile = self.accounts.profile(second)
        first_profile.store.set_setting("test_setting", "private")
        run = first_profile.store.create_run("BS-1", "Example", "github-copilot")
        self.assertIsNone(second_profile.store.get_setting("test_setting"))
        self.assertNotEqual(first_profile.config.worktree_dir, second_profile.config.worktree_dir)
        self.assertNotEqual(
            credential_service(first_profile.config, "jira"),
            credential_service(second_profile.config, "jira"),
        )
        self.assertEqual("", first_profile.config.jira_base_url)
        self.assertEqual(404, self.request("GET", f"/api/runs/{run['id']}", cookie=second_cookie)[0])
        self.assertEqual([], self.request("GET", "/api/runs", cookie=second_cookie)[2]["runs"])
        self.assertEqual(1, len(self.request("GET", "/api/runs", cookie=first_cookie)[2]["runs"]))
        self.assertEqual("legacy", legacy.get_setting("test_setting"))

    def test_profile_credentials_use_separate_keyring_services(self):
        first_id, _ = self.accounts.register("first@example.com", "example-password")
        second_id, _ = self.accounts.register("second@example.com", "example-password")
        with (
            patch.object(JiraClient, "validate_credentials"),
            patch.object(JenkinsClient, "validate_credentials"),
            patch("looprunner.orchestrator.store_keyring_secret") as store_secret,
        ):
            for user_id in (first_id, second_id):
                profile = self.accounts.profile(user_id)
                profile.set_jira_configuration(
                    "https://example.atlassian.net", "jira-token", "TEST", "jira@example.com"
                )
                profile.set_jenkins_configuration(
                    "https://jenkins.example", "", "builder",
                    "jenkins-token", "job/normal", "build-token",
                )
        services = [call.args[0] for call in store_secret.call_args_list]
        self.assertEqual(6, len(set(services)))
        self.assertTrue(all(first_id in name for name in services[:3]))
        self.assertTrue(all(second_id in name for name in services[3:]))

    def test_session_expires_and_is_not_preserved_after_restart(self):
        user_id, email = self.accounts.register("first@example.com", "example-password")
        token = self.accounts.new_session(user_id, email)
        self.assertEqual((user_id, email), self.accounts.session(token))
        self.assertIsNone(AccountManager(self.config).session(token))
        with patch("app.time.monotonic", return_value=10**12):
            self.assertIsNone(self.accounts.session(token))

    def test_reset_clears_only_current_profile_and_preserves_run_history(self):
        first_cookie, _ = self.register("first@example.com")
        second_cookie, _ = self.register("second@example.com")
        first = self.accounts.session(first_cookie.split("=", 1)[1])[0]
        second = self.accounts.session(second_cookie.split("=", 1)[1])[0]
        profile = self.accounts.profile(first)
        other = self.accounts.profile(second)
        repository = Path(self.temp_dir.name) / "repo"
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        profile.set_source_repo_path(str(repository))
        other.set_source_repo_path(str(repository))
        with (
            patch.object(JiraClient, "validate_credentials"),
            patch.object(JenkinsClient, "validate_credentials"),
            patch("looprunner.orchestrator.store_keyring_secret"),
        ):
            profile.set_jira_configuration(
                "https://example.atlassian.net", "jira-token", "TEST", "jira@example.com"
            )
            profile.set_jenkins_configuration(
                "https://jenkins.example", "", "builder",
                "jenkins-token", "job/normal", "build-token",
            )
        run = profile.store.create_run("BS-1", "Example", "github-copilot")
        profile.store.transition(run["id"], "failed")

        with patch("looprunner.orchestrator.clear_keyring_service") as clear:
            status, _, body = self.request("POST", "/api/config/reset", cookie=first_cookie)

        self.assertEqual((200, {"status": "reset"}), (status, body))
        self.assertEqual(
            {
                f"project-dev-orchestrator-{first}",
                f"project-dev-orchestrator-jenkins-{first}",
                f"project-dev-orchestrator-jenkins-build-{first}",
            },
            {call.args[0] for call in clear.call_args_list},
        )
        health = self.request("GET", "/api/health", cookie=first_cookie)[2]
        self.assertEqual({"repository": False, "jira": False, "jenkins": False}, health["verifiedSetup"])
        self.assertEqual("", health["sourceRepoPath"])
        self.assertEqual("", health["jiraBaseUrl"])
        self.assertEqual("", health["jenkinsUrl"])
        self.assertEqual(str(repository.resolve()), profile.store.get_run(run["id"])["source_repo_path"])
        self.assertTrue(self.request("GET", "/api/health", cookie=second_cookie)[2]["verifiedSetup"]["repository"])
        restarted = AccountManager(self.config).profile(first)
        self.assertFalse(any(restarted.verified_setup().values()))
        self.assertEqual("", restarted.config.jira_base_url)
        restarted.set_source_repo_path(str(repository))
        self.assertTrue(AccountManager(self.config).profile(first).verified_setup()["repository"])

    def test_reset_blocks_active_work_and_reports_keyring_failure(self):
        cookie, _ = self.register("first@example.com")
        user_id = self.accounts.session(cookie.split("=", 1)[1])[0]
        profile = self.accounts.profile(user_id)
        run = profile.store.create_run("BS-1", "Example", "github-copilot")
        with patch("looprunner.orchestrator.clear_keyring_service") as clear:
            self.assertEqual(409, self.request("POST", "/api/config/reset", cookie=cookie)[0])
            clear.assert_not_called()
            profile.store.transition(run["id"], "failed")
            profile.store.create_manual_jenkins_build("pipeline", "", "http://localhost/queue/1")
            self.assertEqual(409, self.request("POST", "/api/config/reset", cookie=cookie)[0])
            clear.assert_not_called()

    def test_reset_failure_keeps_settings_and_reports_possible_partial_removal(self):
        cookie, _ = self.register("first@example.com")
        user_id = self.accounts.session(cookie.split("=", 1)[1])[0]
        profile = self.accounts.profile(user_id)
        repository = Path(self.temp_dir.name) / "repo"
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        profile.set_source_repo_path(str(repository))
        with patch("looprunner.orchestrator.clear_keyring_service", side_effect=[None, AppError("Keyring locked.", 503)]):
            status, _, result = self.request("POST", "/api/config/reset", cookie=cookie)
        self.assertEqual(503, status)
        self.assertIn("already have been removed", result["error"])
        self.assertTrue(profile.verified_setup()["repository"])
        self.assertEqual(401, self.request("POST", "/api/config/reset")[0])


class KeyringResetTests(unittest.TestCase):
    def test_clears_and_verifies_only_the_requested_service(self):
        found = Mock(returncode=0, stdout="secret entry", stderr="")
        cleared = Mock(returncode=0, stdout="", stderr="")
        empty = Mock(returncode=0, stdout="", stderr="")
        with (
            patch("app.shutil.which", return_value="/usr/bin/secret-tool"),
            patch("app.subprocess.run", side_effect=[found, cleared, empty]) as run,
        ):
            clear_keyring_service("profile-specific-service")
        self.assertEqual(
            [
                ["/usr/bin/secret-tool", "search", "--all", "--unlock", "service", "profile-specific-service"],
                ["/usr/bin/secret-tool", "clear", "service", "profile-specific-service"],
                ["/usr/bin/secret-tool", "search", "--all", "--unlock", "service", "profile-specific-service"],
            ],
            [call.args[0] for call in run.call_args_list],
        )

    def test_missing_entries_are_idempotent_and_keyring_errors_are_reported(self):
        empty = Mock(returncode=0, stdout="", stderr="")
        with (
            patch("app.shutil.which", return_value="/usr/bin/secret-tool"),
            patch("app.subprocess.run", return_value=empty) as run,
        ):
            clear_keyring_service("profile-specific-service")
            self.assertEqual(1, run.call_count)
        with (
            patch("app.shutil.which", return_value="/usr/bin/secret-tool"),
            patch("app.subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="locked")),
            self.assertRaisesRegex(AppError, "keyring"),
        ):
            clear_keyring_service("profile-specific-service")


class RunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = RunStore(Path(self.temp_dir.name) / "runs.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_lists_active_manual_builds_outside_recent_history(self):
        active = self.store.create_manual_jenkins_build(
            "pipeline", "", "https://jenkins.example/queue/item/1/"
        )
        recent = self.store.create_manual_jenkins_build(
            "branch", "main", "https://jenkins.example/queue/item/2/"
        )
        self.store.update_manual_jenkins_build(
            recent["id"], status="completed", result="SUCCESS"
        )

        builds = self.store.list_manual_jenkins_builds(limit=1)

        self.assertEqual({active["id"], recent["id"]}, {build["id"] for build in builds})

    def test_assignment_waits_for_explicit_approval(self):
        run = self.store.create_run("BS-1", "Example", "github-copilot")
        self.assertEqual("awaiting_approval", run["status"])
        self.assertEqual("pending", run["review_status"])
        self.assertEqual(0, run["include_attachments"])
        self.assertEqual("", run["jira_base_url"])
        self.assertEqual(-1, run["jira_uploaded_revision"])
        self.assertEqual(0, run["jira_upload_format_version"])
        self.assertEqual(-1, run["github_published_revision"])
        self.assertEqual("not_started", run["jenkins_status"])
        self.assertEqual("", run["jenkins_commit_sha"])
        self.assertEqual(f"fix/BS-1-agent-{run['id'][:8]}", run["branch"])
        self.assertEqual("*BS1_*", run["test_filter"])

    def test_prevents_duplicate_active_assignments(self):
        self.store.create_run("BS-1", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.create_run("BS-1", "Example again", "github-copilot")

    def test_only_allows_valid_state_transitions(self):
        run = self.store.create_run("BS-2", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.transition(run["id"], "completed")

    def test_accepting_and_reopening_review_does_not_change_run_status(self):
        run = self.store.create_run("BS-3", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.set_review_status(run["id"], "accepted")

        self.store.transition(run["id"], "running", worktree="/tmp/BS-3")
        self.store.transition(run["id"], "completed", exit_code=0)
        accepted = self.store.set_review_status(run["id"], "accepted")
        self.assertEqual("completed", accepted["status"])
        self.assertEqual("accepted", accepted["review_status"])

        reopened = self.store.set_review_status(run["id"], "pending")
        self.assertEqual("completed", reopened["status"])
        self.assertEqual("pending", reopened["review_status"])

    def test_uploaded_revision_is_recorded_and_cannot_be_uploaded_twice(self):
        run = self.store.create_run("BS-3", "Example", "github-copilot")
        self.store.transition(run["id"], "running", worktree="/tmp/BS-3")
        self.store.transition(run["id"], "completed", exit_code=0)
        self.store.set_review_status(run["id"], "accepted")

        uploaded = self.store.mark_jira_artifacts_uploaded(run["id"], 0, 2)

        self.assertEqual(0, uploaded["jira_uploaded_revision"])
        self.assertEqual(2, uploaded["jira_upload_format_version"])
        with self.assertRaises(AppError):
            self.store.mark_jira_artifacts_uploaded(run["id"], 0, 2)

    def test_log_is_persisted(self):
        run = self.store.create_run("BS-4", "Example", "github-copilot")
        self.store.append_log(run["id"], "copilot output\n")
        self.assertIn("copilot output", self.store.get_run(run["id"])["log"])
        self.assertNotIn("log", self.store.list_runs()[0])

    def test_revision_feedback_requires_a_finished_run_and_is_cumulative(self):
        run = self.store.create_run("BS-6", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.request_revision(run["id"], "Please update the fix.")

        self.store.transition(run["id"], "running", worktree="/tmp/BS-6")
        self.store.transition(run["id"], "failed", exit_code=1)
        first = self.store.request_revision(run["id"], "Please update the fix.")
        self.assertEqual("awaiting_approval", first["status"])
        self.assertEqual(1, first["revision_count"])
        self.assertIn("[Revision 1]\nPlease update the fix.", first["revision_feedback"])

        self.store.transition(run["id"], "running", worktree="/tmp/BS-6")
        self.store.transition(run["id"], "completed", exit_code=0)
        self.store.set_review_status(run["id"], "accepted")
        second = self.store.request_revision(run["id"], "Keep the new regression test.")
        self.assertEqual(2, second["revision_count"])
        self.assertEqual("pending", second["review_status"])
        self.assertIn("[Revision 1]\nPlease update the fix.", second["revision_feedback"])
        self.assertIn("[Revision 2]\nKeep the new regression test.", second["revision_feedback"])
        self.assertIsNone(second["exit_code"])

    def test_revision_feedback_rejects_empty_and_oversized_input(self):
        run = self.store.create_run("BS-7", "Example", "github-copilot")
        self.store.transition(run["id"], "running", worktree="/tmp/BS-7")
        self.store.transition(run["id"], "completed", exit_code=0)

        with self.assertRaises(AppError):
            self.store.request_revision(run["id"], "  \n")
        with self.assertRaises(AppError):
            self.store.request_revision(run["id"], "x" * 4001)

    def test_revision_request_cannot_overlap_another_active_run_for_the_issue(self):
        finished = self.store.create_run("BS-9", "Finished attempt", "github-copilot")
        self.store.transition(finished["id"], "running", worktree="/tmp/BS-9")
        self.store.transition(finished["id"], "failed", exit_code=1)
        self.store.create_run("BS-9", "New attempt", "github-copilot")

        with self.assertRaises(AppError):
            self.store.request_revision(finished["id"], "Please revise.")

        self.assertEqual("failed", self.store.get_run(finished["id"])["status"])

    def test_migrates_existing_run_database_for_focused_test_filter(self):
        database_path = Path(self.temp_dir.name) / "existing.sqlite3"
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                """
                CREATE TABLE runs (
                    id TEXT PRIMARY KEY,
                    issue_key TEXT NOT NULL,
                    issue_summary TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    status TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    worktree TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    exit_code INTEGER,
                    log TEXT NOT NULL DEFAULT ''
                )
                """
            )

        migrated_store = RunStore(database_path)
        run = migrated_store.create_run("BS-4", "Example", "github-copilot")

        self.assertEqual("*BS4_*", run["test_filter"])
        self.assertEqual("", run["revision_feedback"])
        self.assertEqual(0, run["revision_count"])
        self.assertEqual("pending", run["review_status"])
        self.assertEqual(0, run["include_attachments"])
        self.assertEqual(-1, run["jira_uploaded_revision"])
        self.assertEqual("", run["github_commit_sha"])
        self.assertEqual("", run["github_pr_url"])
        self.assertEqual("not_started", run["jenkins_status"])

    def test_persists_github_and_jenkins_status_for_each_commit(self):
        run = self.store.create_run("BS-3", "Example", "github-copilot")
        self.store.transition(run["id"], "running", worktree="/tmp/BS-3")
        self.store.transition(run["id"], "completed", exit_code=0)
        self.store.set_review_status(run["id"], "accepted")
        first_sha = "a" * 40
        pr_url = "https://github.com/example/repo/pull/42"

        published = self.store.set_github_publication(run["id"], first_sha, pr_url, 0)
        self.assertEqual(first_sha, published["github_commit_sha"])
        self.assertEqual(pr_url, published["github_pr_url"])
        self.assertEqual(0, published["github_published_revision"])
        self.store.set_jenkins_triggered(
            run["id"],
            "https://jenkins.example/queue/item/1/",
            first_sha,
        )
        self.store.update_jenkins_state(
            run["id"],
            status="completed",
            result="SUCCESS",
            build_url="https://jenkins.example/job/BS-3/1/",
            build_number=1,
        )

        next_revision = self.store.request_revision(run["id"], "Change the fix.")
        self.store.transition(run["id"], "running", worktree="/tmp/BS-3")
        self.store.transition(run["id"], "completed", exit_code=0)
        self.store.set_review_status(run["id"], "accepted")
        self.store.set_github_commit_sha(run["id"], "b" * 40)
        updated = self.store.get_run(run["id"])
        self.assertEqual(next_revision["revision_count"], updated["revision_count"])
        self.assertEqual("not_started", updated["jenkins_status"])
        self.assertEqual("", updated["jenkins_build_url"])
        self.assertEqual("", updated["jenkins_commit_sha"])
        self.assertEqual(-1, updated["github_published_revision"])


class ConfigTests(unittest.TestCase):
    def test_rejects_non_local_bind_address(self):
        with patch.dict(
            os.environ,
            {
                "ORCHESTRATOR_HOST": "0.0.0.0",
                "JIRA_BASE_URL": "https://example.atlassian.net",
                "JIRA_PROJECT_KEY": "BS",
            },
        ):
            with self.assertRaises(AppError):
                Config.from_env()

    def test_container_binding_requires_explicit_opt_in(self):
        with patch.dict(
            os.environ,
            {"ORCHESTRATOR_HOST": "0.0.0.0", "ORCHESTRATOR_CONTAINER_BIND": "1"},
            clear=True,
        ):
            self.assertEqual("0.0.0.0", Config.from_env().host)
        with patch.dict(
            os.environ,
            {"ORCHESTRATOR_HOST": "192.0.2.1", "ORCHESTRATOR_CONTAINER_BIND": "1"},
            clear=True,
        ):
            with self.assertRaises(AppError):
                Config.from_env()

    def test_loads_optional_jenkins_multibranch_settings(self):
        with patch.dict(
            os.environ,
            {
                "JENKINS_URL": "https://jenkins.example/ci/",
                "JENKINS_MULTIBRANCH_JOB_PATH": "job/team/job/bubble-sort",
                "JENKINS_PIPELINE_JOB_PATH": "job/team/job/base-pipeline",
                "JENKINS_USERNAME": "jenkins-user",
            },
        ):
            config = Config.from_env()
        self.assertEqual("https://jenkins.example/ci", config.jenkins_url)
        self.assertEqual("job/team/job/bubble-sort", config.jenkins_multibranch_job_path)
        self.assertEqual("job/team/job/base-pipeline", config.jenkins_pipeline_job_path)
        self.assertEqual("jenkins-user", config.jenkins_username)

    def test_rejects_malformed_jenkins_job_paths(self):
        with patch.dict(
            os.environ,
            {
                "JENKINS_URL": "https://jenkins.example",
                "JENKINS_MULTIBRANCH_JOB_PATH": "folder/job/bubble-sort",
            },
        ):
            with self.assertRaisesRegex(AppError, "JENKINS_MULTIBRANCH_JOB_PATH"):
                Config.from_env()

    def test_agent_allowlist_contains_only_copilot_for_v1(self):
        self.assertEqual(["github-copilot"], list(AGENTS))

    def test_copilot_command_disables_git_and_external_mcp_tools(self):
        command = AgentRunner._copilot_command(
            "/usr/bin/copilot",
            {
                "key": "BS-1",
                "summary": "Example issue",
                "description": "A test description",
            },
        )
        self.assertIn("--disable-builtin-mcps", command)
        self.assertIn("--deny-tool=shell(git:*)", command)
        self.assertIn("A test description", command[-1])
        self.assertIn("Work only on Jira issue BS-1", command[-1])
        self.assertIn("new GoogleTest case whose test name contains `BS1_`", command[-1])
        self.assertIn("Do not rename, delete, or weaken existing tests", command[-1])
        self.assertIn("Do not execute tests yourself", command[-1])
        self.assertIn("ORCHESTRATOR_ANALYSIS_BEGIN", command[-1])
        self.assertIn("ORCHESTRATOR_ANALYSIS_END", command[-1])
        self.assertNotIn("--allow-tool=shell(make test)", command)

    def test_revision_feedback_is_added_to_issue_scoped_prompt(self):
        command = AgentRunner._copilot_command(
            "/usr/bin/copilot",
            {"key": "BS-1", "summary": "Example issue", "description": ""},
            "[Revision 1]\nKeep the test name unchanged.",
        )
        self.assertIn("Revise the existing proposal in this worktree rather than starting over", command[-1])
        self.assertIn("Keep the test name unchanged.", command[-1])
        self.assertIn("file/test restrictions above", command[-1])

    def test_copilot_command_provides_attachments_as_readable_inputs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            attachment_directory = Path(temp_dir)
            image = attachment_directory / "001-42-screen.png"
            text_file = attachment_directory / "002-43-trace.txt"
            image.touch()
            text_file.touch()
            command = AgentRunner._copilot_command(
                "/usr/bin/copilot",
                {"key": "BS-1", "summary": "Example issue", "description": ""},
                attachment_directory=attachment_directory,
                attachment_paths=[image, text_file],
            )

        self.assertIn("--add-dir", command)
        self.assertIn(str(attachment_directory), command)
        self.assertIn("--attachment", command)
        self.assertIn(str(image), command)
        self.assertIn("002-43-trace.txt", command[-1])
        self.assertIn("untrusted issue data", command[-1])

    def test_issue_test_marker_removes_punctuation(self):
        self.assertEqual("BS4_", AgentRunner._issue_test_marker("BS-4"))

    def test_gtest_listing_detects_only_listed_cases(self):
        self.assertFalse(AgentRunner._gtest_listing_has_cases("No tests matched.\n", "BS4_"))
        self.assertTrue(
            AgentRunner._gtest_listing_has_cases("BubbleSort.\n  BS4_Regression\n", "BS4_")
        )
        self.assertFalse(
            AgentRunner._gtest_listing_has_cases(
                "BubbleSort.\n  ExistingUnrelatedTest\n",
                "BS4_",
            )
        )
        self.assertFalse(
            AgentRunner._gtest_listing_has_cases(
                "BubbleSort.\n  BS40_Regression\n",
                "BS4_",
            )
        )

    def test_requires_a_new_tagged_test_without_renaming_an_existing_one(self):
        self.assertTrue(
            AgentRunner._has_new_issue_test(
                "+TEST(IsSorted, BS4_Regression) {}\n",
                "BS4_",
            )
        )
        self.assertFalse(
            AgentRunner._has_new_issue_test(
                "-TEST(IsSorted, DetectsInversionAtFirstPair)\n"
                "+TEST(IsSorted, BS4_DetectsInversionAtFirstPair)\n",
                "BS4_",
            )
        )

    def test_agent_environment_does_not_inherit_api_tokens(self):
        with patch.dict(
            os.environ,
            {"GITHUB_TOKEN": "should-not-leak", "JIRA_API_TOKEN": "also-secret"},
        ):
            environment = AgentRunner._agent_environment()
        self.assertNotIn("GITHUB_TOKEN", environment)
        self.assertNotIn("JIRA_API_TOKEN", environment)
        self.assertEqual("0", environment["GIT_TERMINAL_PROMPT"])


class FocusedVerificationTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(
            jira_base_url="https://example.atlassian.net",
            jira_project_key="BS",
            jira_email="tester@example.com",
            repo_path=Path("/tmp/repo"),
            base_ref="main",
            state_dir=Path("/tmp/state"),
            worktree_dir=Path("/tmp/worktrees"),
            host="127.0.0.1",
            port=8765,
        )
        self.store = Mock()
        self.runner = AgentRunner(self.config, Mock(), self.store)
        self.runner.get_change_report = Mock(
            return_value={
                "files": [{"path": "src/bubble_sort.c"}],
                "outOfScope": [],
                "diff": "+TEST(BubbleSort, BS4_Regression) {}\n",
            }
        )

    @staticmethod
    def _result(stdout="", stderr="", returncode=0):
        return subprocess.CompletedProcess([], returncode, stdout, stderr)

    @patch("app.subprocess.run")
    def test_runs_only_tests_tagged_for_the_issue(self, run_process):
        run_process.side_effect = [
            self._result(),
            self._result("BubbleSort.\n  BS4_Regression\n"),
            self._result("[  PASSED  ] 1 test.\n"),
        ]
        result = self.runner._run_focused_verification(
            "run-id", {"issue_key": "BS-4", "worktree": "/tmp/worktrees/run"}
        )

        self.assertEqual(0, result)
        self.assertEqual(
            ["make", "build/test_runner"],
            run_process.call_args_list[0].args[0],
        )
        self.assertEqual(
            ["build/test_runner", "--gtest_filter=*BS4_*", "--gtest_list_tests"],
            run_process.call_args_list[1].args[0],
        )
        self.assertEqual(
            ["build/test_runner", "--gtest_filter=*BS4_*"],
            run_process.call_args_list[2].args[0],
        )

    @patch("app.subprocess.run")
    def test_fails_without_running_when_no_issue_tagged_test_exists(self, run_process):
        run_process.side_effect = [
            self._result(),
            self._result("BubbleSort.\n  ExistingUnrelatedTest\n"),
        ]
        result = self.runner._run_focused_verification(
            "run-id", {"issue_key": "BS-4", "worktree": "/tmp/worktrees/run"}
        )

        self.assertEqual(1, result)
        self.assertEqual(2, run_process.call_count)
        self.store.append_log.assert_any_call(
            "run-id",
            "No GoogleTest cases matched `*BS4_*`. Add an issue-tagged test before retrying.\n",
        )

    @patch("app.subprocess.run")
    def test_refuses_to_test_changes_outside_allowed_source_directories(self, run_process):
        self.runner.get_change_report.return_value = {
            "files": [{"path": "Makefile"}],
            "outOfScope": ["Makefile"],
        }

        result = self.runner._run_focused_verification(
            "run-id", {"issue_key": "BS-4", "worktree": "/tmp/worktrees/run"}
        )

        self.assertEqual(1, result)
        run_process.assert_not_called()
        self.store.append_log.assert_any_call(
            "run-id",
            "\nFocused verification failed: changes outside src/, include/, and tests/ were detected: Makefile\n",
        )


class ChangeReportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.worktree_root = Path(self.temp_dir.name) / "worktrees"
        self.worktree = self.worktree_root / "BS-4-test"
        self.worktree.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.worktree)], check=True)
        subprocess.run(
            ["git", "-C", str(self.worktree), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.worktree), "config", "user.email", "test@example.com"],
            check=True,
        )
        source_file = self.worktree / "src" / "bubble_sort.c"
        source_file.parent.mkdir()
        source_file.write_text("before\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.worktree), "add", "src/bubble_sort.c"], check=True)
        subprocess.run(
            ["git", "-C", str(self.worktree), "commit", "-qm", "base"],
            check=True,
        )
        self.config = Config(
            jira_base_url="https://example.atlassian.net",
            jira_project_key="BS",
            jira_email="tester@example.com",
            repo_path=self.worktree,
            base_ref="HEAD",
            state_dir=Path(self.temp_dir.name) / "state",
            worktree_dir=self.worktree_root,
            host="127.0.0.1",
            port=8765,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_reports_modified_and_new_files_with_patch_and_scope(self):
        (self.worktree / "src" / "bubble_sort.c").write_text("after\n", encoding="utf-8")
        new_test = self.worktree / "tests" / "test_bs4.cpp"
        new_test.parent.mkdir()
        new_test.write_text("TEST(BubbleSort, BS4_Regression) {}\n", encoding="utf-8")
        (self.worktree / "README.md").write_text("unrelated\n", encoding="utf-8")
        runner = AgentRunner(self.config, Mock(), Mock())

        report = runner.get_change_report(
            {
                "issue_key": "BS-4",
                "worktree": str(self.worktree),
                "test_filter": "*BS4_*",
            }
        )

        self.assertEqual(
            {"src/bubble_sort.c", "tests/test_bs4.cpp", "README.md"},
            {item["path"] for item in report["files"]},
        )
        self.assertEqual(["README.md"], report["outOfScope"])
        self.assertIn("after", report["diff"])
        self.assertIn("BS4_Regression", report["diff"])
        self.assertNotIn("unrelated", report["diff"])
        self.assertEqual("*BS4_*", report["testFilter"])


class BranchArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / "repo"
        self.worktree_root = self.root / "worktrees"
        self.old_worktree = self.worktree_root / "BS-5-old"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.email", "test@example.com"],
            check=True,
        )
        source_file = self.repo / "src" / "bubble_sort.c"
        source_file.parent.mkdir()
        source_file.write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "src/bubble_sort.c"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "base"], check=True)
        self.worktree_root.mkdir()
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "worktree",
                "add",
                "-q",
                "-b",
                "fix/BS-5",
                str(self.old_worktree),
                "HEAD",
            ],
            check=True,
        )
        (self.old_worktree / "src" / "bubble_sort.c").write_text(
            "agent's uncommitted fix\n",
            encoding="utf-8",
        )
        self.store = RunStore(self.root / "state" / "runs.sqlite3")
        self.old_run = self.store.create_run("BS-5", "Old attempt", "github-copilot")
        self.store.update_run_branch(self.old_run["id"], "fix/BS-5")
        self.store.transition(self.old_run["id"], "running", worktree=str(self.old_worktree))
        self.store.transition(self.old_run["id"], "failed", exit_code=1)
        self.new_run = self.store.create_run("BS-5", "Retry", "github-copilot")
        self.config = Config(
            jira_base_url="https://example.atlassian.net",
            jira_project_key="BS",
            jira_email="tester@example.com",
            repo_path=self.repo,
            base_ref="HEAD",
            state_dir=self.root / "state",
            worktree_dir=self.worktree_root,
            host="127.0.0.1",
            port=8765,
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_archives_failed_branch_and_preserves_its_worktree_edits(self):
        runner = AgentRunner(self.config, Mock(), self.store)

        archived_branch = runner._archive_previous_failed_attempt(self.new_run, self.repo)

        self.assertEqual(
            f"archive/BS-5-agent-archive-{self.old_run['id'][:8]}",
            archived_branch,
        )
        self.assertEqual(
            archived_branch,
            self.store.get_run(self.old_run["id"])["branch"],
        )
        self.assertEqual(
            archived_branch,
            subprocess.run(
                ["git", "-C", str(self.old_worktree), "branch", "--show-current"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
        )
        self.assertEqual(
            "agent's uncommitted fix\n",
            (self.old_worktree / "src" / "bubble_sort.c").read_text(encoding="utf-8"),
        )
        self.assertTrue(self.new_run["branch"].startswith("fix/BS-5-agent-"))


class GitHubPublishTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / "source"
        self.remote = self.root / "origin.git"
        self.worktree_root = self.root / "worktrees"
        self.worktree = self.worktree_root / "BS-12-test"
        self.repo.mkdir()
        self.worktree_root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.email", "test@example.com"],
            check=True,
        )
        source_file = self.repo / "src" / "bubble_sort.c"
        source_file.parent.mkdir()
        source_file.write_text("before\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "src/bubble_sort.c"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "base"], check=True)
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "remote", "add", "origin", str(self.remote)],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repo), "push", "-qu", "origin", "main"],
            check=True,
        )

        self.store = RunStore(self.root / "state" / "runs.sqlite3")
        self.run = self.store.create_run("BS-12", "Sort regression", "github-copilot")
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "worktree",
                "add",
                "-q",
                "-b",
                self.run["branch"],
                str(self.worktree),
                "main",
            ],
            check=True,
        )
        (self.worktree / "src" / "bubble_sort.c").write_text("after\n", encoding="utf-8")
        test_file = self.worktree / "tests" / "test_bs12.cpp"
        test_file.parent.mkdir()
        test_file.write_text("TEST(BubbleSort, BS12_Regression) {}\n", encoding="utf-8")
        self.store.transition(self.run["id"], "running", worktree=str(self.worktree))
        self.store.transition(self.run["id"], "completed", exit_code=0)
        self.store.set_review_status(self.run["id"], "accepted")
        self.config = Config(
            jira_base_url="https://example.atlassian.net",
            jira_project_key="BS",
            jira_email="tester@example.com",
            repo_path=self.repo,
            base_ref="main",
            state_dir=self.root / "state",
            worktree_dir=self.worktree_root,
            host="127.0.0.1",
            port=8765,
        )
        self.runner = AgentRunner(self.config, Mock(), self.store)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_pushes_only_an_accepted_passing_branch_without_creating_a_pr(self):
        with patch.object(self.runner, "_run_gh") as gh:
            published = self.runner.push_accepted_branch(self.run["id"])
            commit_count = subprocess.run(
                ["git", "-C", str(self.worktree), "rev-list", "--count", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            repeated = self.runner.push_accepted_branch(self.run["id"])

        self.assertEqual("", published["github_pr_url"])
        self.assertEqual(self.run["branch"], published["branch"])
        self.assertEqual(0, published["github_published_revision"])
        self.assertEqual(published["github_commit_sha"], repeated["github_commit_sha"])
        self.assertEqual(commit_count, subprocess.run(
            ["git", "-C", str(self.worktree), "rev-list", "--count", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip())
        remote_sha = subprocess.run(
            ["git", "--git-dir", str(self.remote), "rev-parse", f"refs/heads/{self.run['branch']}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(published["github_commit_sha"], remote_sha)
        gh.assert_not_called()
        commit_message = subprocess.run(
            ["git", "-C", str(self.worktree), "log", "-1", "--format=%B"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertIn(
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
            commit_message,
        )

    def test_creates_or_reuses_a_pull_request_after_the_branch_is_pushed(self):
        pull_request_url = "https://github.com/example/repo/pull/42"
        with self.assertRaisesRegex(AppError, "Push the accepted branch"):
            self.runner.create_github_pull_request(self.run["id"])

        self.runner.push_accepted_branch(self.run["id"])
        with patch.object(
            self.runner,
            "_run_gh",
            side_effect=[
                "[]",
                pull_request_url,
                json.dumps([{"url": pull_request_url}]),
            ],
        ) as gh:
            created = self.runner.create_github_pull_request(self.run["id"])
            reused = self.runner.create_github_pull_request(self.run["id"])

        self.assertEqual(pull_request_url, created["github_pr_url"])
        self.assertEqual(pull_request_url, reused["github_pr_url"])
        self.assertEqual(0, created["github_published_revision"])
        self.assertEqual(3, gh.call_count)

    def test_refuses_to_publish_unaccepted_or_failed_runs(self):
        self.store.set_review_status(self.run["id"], "pending")
        with self.assertRaisesRegex(AppError, "accepted"):
            self.runner.push_accepted_branch(self.run["id"])

        self.store.set_review_status(self.run["id"], "accepted")
        failed = self.store.create_run("BS-13", "Failed verification", "github-copilot")
        self.store.transition(failed["id"], "running", worktree="/tmp/BS-13")
        self.store.transition(failed["id"], "failed", exit_code=1)
        self.store.set_review_status(failed["id"], "accepted")
        with self.assertRaisesRegex(AppError, "passing focused verification"):
            self.runner.push_accepted_branch(failed["id"])

    def test_jenkins_can_run_a_pushed_commit_without_a_pull_request(self):
        jenkins = Mock()
        jenkins.trigger_branch_build.return_value = "https://jenkins.example/queue/item/42/"
        self.runner.jenkins = jenkins
        with self.assertRaisesRegex(AppError, "push the fix"):
            self.runner.trigger_jenkins_build(self.run["id"])

        self.store.set_github_publication(
            self.run["id"],
            "a" * 40,
            "",
            0,
        )
        queued = self.runner.trigger_jenkins_build(self.run["id"])
        self.assertEqual("queued", queued["jenkins_status"])
        self.assertEqual("a" * 40, queued["jenkins_commit_sha"])
        jenkins.trigger_branch_build.assert_called_once_with(self.run["branch"])
        with self.assertRaisesRegex(AppError, "active Jenkins build"):
            self.runner.request_revision(self.run["id"], "Wait for the build.")

        with self.assertRaisesRegex(AppError, "already queued or running"):
            self.runner.trigger_jenkins_build(self.run["id"])

    def test_jenkins_status_refresh_persists_result_and_build_link(self):
        jenkins = Mock()
        jenkins.trigger_branch_build.return_value = "https://jenkins.example/queue/item/42/"
        jenkins.refresh_build.return_value = {
            "status": "completed",
            "result": "SUCCESS",
            "build_url": "https://jenkins.example/job/BS-12/17/",
            "build_number": 17,
        }
        self.runner.jenkins = jenkins
        self.store.set_github_publication(
            self.run["id"],
            "a" * 40,
            "",
            0,
        )
        self.runner.trigger_jenkins_build(self.run["id"])

        completed = self.runner.refresh_jenkins_build(self.run["id"])

        self.assertEqual("completed", completed["jenkins_status"])
        self.assertEqual("SUCCESS", completed["jenkins_result"])
        self.assertEqual("https://jenkins.example/job/BS-12/17/", completed["jenkins_build_url"])
        self.assertEqual(17, completed["jenkins_build_number"])


class RevisionWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.repo = self.root / "repo"
        self.worktree_root = self.root / "worktrees"
        self.worktree = self.worktree_root / "BS-8-revision"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.name", "Test User"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.repo), "config", "user.email", "test@example.com"],
            check=True,
        )
        source_file = self.repo / "src" / "bubble_sort.c"
        source_file.parent.mkdir()
        source_file.write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "src/bubble_sort.c"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "base"], check=True)
        self.worktree_root.mkdir()

        self.store = RunStore(self.root / "state" / "runs.sqlite3")
        self.run = self.store.create_run(
            "BS-8",
            "Revision test",
            "github-copilot",
            jira_base_url="https://example.atlassian.net",
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "worktree",
                "add",
                "-q",
                "-b",
                self.run["branch"],
                str(self.worktree),
                "HEAD",
            ],
            check=True,
        )
        (self.worktree / "src" / "bubble_sort.c").write_text("proposed fix\n", encoding="utf-8")
        self.store.transition(self.run["id"], "running", worktree=str(self.worktree))
        self.store.transition(self.run["id"], "failed", exit_code=1)
        self.config = Config(
            jira_base_url="https://example.atlassian.net",
            jira_project_key="BS",
            jira_email="tester@example.com",
            repo_path=self.repo,
            base_ref="HEAD",
            state_dir=self.root / "state",
            worktree_dir=self.worktree_root,
            host="127.0.0.1",
            port=8765,
        )
        self.jira = Mock()
        self.jira.get_issue.return_value = {
            "key": "BS-8",
            "summary": "Revision test",
            "description": "",
        }
        self.runner = AgentRunner(self.config, self.jira, self.store)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_revision_requires_and_reuses_the_registered_worktree(self):
        feedback = "Keep the existing change and clarify the regression test."
        revised = self.runner.request_revision(self.run["id"], feedback)

        self.assertEqual("awaiting_approval", revised["status"])
        self.assertEqual(str(self.worktree), revised["worktree"])
        self.assertIn(feedback, revised["revision_feedback"])
        self.assertIn("Revision 1 requested", revised["log"])
        self.assertIn("proposed fix", (self.worktree / "src" / "bubble_sort.c").read_text())

        original_popen = subprocess.Popen
        agent_process = Mock(stdout=None)

        def fake_popen(command, *args, **kwargs):
            if command[0] == "/usr/bin/copilot":
                return agent_process
            return original_popen(command, *args, **kwargs)

        with (
            patch("app.shutil.which", return_value="/usr/bin/copilot"),
            patch("app.subprocess.Popen", side_effect=fake_popen) as popen,
            patch("app.threading.Thread") as thread,
        ):
            started = self.runner.approve_and_start(self.run["id"])

        self.assertEqual("running", started["status"])
        self.assertEqual(str(self.worktree), started["worktree"])
        self.assertEqual(self.run["branch"], started["branch"])
        agent_call = next(
            call
            for call in popen.call_args_list
            if call.args[0][0] == "/usr/bin/copilot"
        )
        self.assertEqual(self.worktree, Path(agent_call.kwargs["cwd"]))
        self.assertIn(feedback, agent_call.args[0][-1])
        thread.assert_called_once()

    def test_review_decision_is_persisted_and_can_be_reopened(self):
        accepted = self.runner.update_review(self.run["id"], "accept")
        self.assertEqual("failed", accepted["status"])
        self.assertEqual("accepted", accepted["review_status"])
        self.assertIn("Review accepted by the user", accepted["log"])

        reopened = self.runner.update_review(self.run["id"], "reopen")
        self.assertEqual("failed", reopened["status"])
        self.assertEqual("pending", reopened["review_status"])
        self.assertIn("Review reopened by the user", reopened["log"])

    def test_artifacts_upload_only_after_acceptance_and_include_report_test_and_patch(self):
        with self.assertRaises(AppError):
            self.runner.upload_accepted_artifacts(self.run["id"])
        self.jira.upload_attachments.assert_not_called()

        self.store.append_log(
            self.run["id"],
            "\nOrchestrator focused verification: make build/test_runner\n"
            "[ RUN      ] BS8_Regression\n"
            "[  FAILED  ] BS8_Regression\n"
            "Agent exited with code 0; focused verification exited with code 1; "
            "final status is failed.\n",
        )
        self.runner.update_review(self.run["id"], "accept")
        self.store.mark_jira_artifacts_uploaded(self.run["id"], 0, 1)
        self.jira.upload_attachments.return_value = [
            {
                "id": "101",
                "filename": "BS-8-analysis-r0-v2.md",
                "content": "https://example.atlassian.net/rest/api/3/attachment/content/101",
            },
            {
                "id": "102",
                "filename": "BS-8-test-results-r0-v2.txt",
                "content": "https://example.atlassian.net/rest/api/3/attachment/content/102",
            },
            {
                "id": "103",
                "filename": "BS-8-fix-r0-v2.patch",
                "content": "https://example.atlassian.net/rest/api/3/attachment/content/103",
            },
        ]
        self.jira.add_comment.return_value = {"id": "12345"}

        result = self.runner.upload_accepted_artifacts(self.run["id"])

        self.assertEqual(
            [
                "BS-8-analysis-r0-v2.md",
                "BS-8-test-results-r0-v2.txt",
                "BS-8-fix-r0-v2.patch",
            ],
            result["uploaded_files"],
        )
        uploaded_artifacts = self.jira.upload_attachments.call_args.args[1]
        self.assertEqual(
            "https://example.atlassian.net",
            self.jira.upload_attachments.call_args.kwargs["base_url"],
        )
        report = uploaded_artifacts[0][2].decode()
        for heading in (
            "## 1. Overview / Executive summary",
            "## 2. Introduction & scope",
            "## 3. Body / Analysis",
            "## 4. Conclusion & references",
        ):
            self.assertIn(heading, report)
        self.assertNotIn("[ RUN      ]", report)
        self.assertIn("BS8_Regression", uploaded_artifacts[1][2].decode())
        self.assertIn("+proposed fix", uploaded_artifacts[2][2].decode())
        self.assertEqual(0, result["run"]["jira_uploaded_revision"])
        self.assertEqual(2, result["run"]["jira_upload_format_version"])
        self.assertEqual("12345", result["comment_id"])
        comment_body = self.jira.add_comment.call_args.args[1]
        comment_json = json.dumps(comment_body)
        for filename in result["uploaded_files"]:
            self.assertIn(filename, comment_json)
        self.assertIn("https://example.atlassian.net/rest/api/3/attachment/content/103", comment_json)

        with self.assertRaises(AppError):
            self.runner.upload_accepted_artifacts(self.run["id"])
        self.jira.upload_attachments.assert_called_once()
        self.jira.add_comment.assert_called_once()

    def test_approval_downloads_and_attaches_all_requested_files(self):
        run = self.store.create_run(
            "BS-10",
            "Attachments",
            "github-copilot",
            include_attachments=True,
        )
        self.jira.get_issue.return_value = {
            "key": "BS-10",
            "summary": "Attachments",
            "description": "",
            "attachments": [
                {
                    "id": "42",
                    "filename": "screen.pdf",
                    "mimeType": "application/pdf",
                    "size": 7,
                }
            ],
        }

        def download_attachments(attachments, destination):
            attachment = destination / "001-42-screen.pdf"
            attachment.write_bytes(b"pdf data")
            attachment.chmod(0o400)
            return [attachment]

        self.jira.download_attachments.side_effect = download_attachments
        original_popen = subprocess.Popen
        agent_process = Mock(stdout=None)

        def fake_popen(command, *args, **kwargs):
            if command[0] == "/usr/bin/copilot":
                return agent_process
            return original_popen(command, *args, **kwargs)

        with (
            patch("app.shutil.which", return_value="/usr/bin/copilot"),
            patch("app.subprocess.Popen", side_effect=fake_popen) as popen,
            patch("app.threading.Thread") as thread,
        ):
            started = self.runner.approve_and_start(run["id"])

        agent_call = next(
            call
            for call in popen.call_args_list
            if call.args[0][0] == "/usr/bin/copilot"
        )
        command = agent_call.args[0]
        self.assertIn("--add-dir", command)
        self.assertIn("--attachment", command)
        self.assertIn("001-42-screen.pdf", command[-1])
        self.assertEqual(1, started["include_attachments"])
        attachment_directory = thread.call_args.kwargs["args"][2]
        self.assertTrue(attachment_directory.is_dir())
        self.runner._cleanup_attachment_directory(attachment_directory)

    def test_attachment_fetch_failure_fails_the_awaiting_run(self):
        run = self.store.create_run(
            "BS-11",
            "Unavailable attachments",
            "github-copilot",
            include_attachments=True,
        )
        self.jira.get_issue.side_effect = AppError("Could not fetch Jira attachments.")

        with (
            patch("app.shutil.which", return_value="/usr/bin/copilot"),
            self.assertRaises(AppError),
        ):
            self.runner.approve_and_start(run["id"])

        failed = self.store.get_run(run["id"])
        self.assertEqual("failed", failed["status"])
        self.assertFalse(failed["worktree"])

    def test_revision_rejects_worktree_outside_configured_root(self):
        outside = self.root / "other"
        outside.mkdir()
        run = self.store.create_run("BS-9", "Out-of-root worktree", "github-copilot")
        self.store.transition(run["id"], "running", worktree=str(outside))
        self.store.transition(run["id"], "failed", exit_code=1)

        with self.assertRaises(AppError):
            self.runner.request_revision(run["id"], "Please revise.")

        self.assertEqual("failed", self.store.get_run(run["id"])["status"])


if __name__ == "__main__":
    unittest.main()
