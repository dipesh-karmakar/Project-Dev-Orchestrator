import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

from app import (
    AGENTS,
    AgentRunner,
    AppError,
    Config,
    JiraClient,
    Orchestrator,
    RunStore,
    adf_to_text,
    make_handler,
    normalize_jira_base_url,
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
            with patch("app.urlopen", return_value=io.BytesIO(payload)) as open_url:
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

        with patch("app.urlopen", return_value=io.BytesIO(response_body)) as open_url:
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

        with patch("app.urlopen", return_value=io.BytesIO(response_body)) as open_url:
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
            with patch("app.urlopen") as open_url:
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


class JiraUrlConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config = Config(
            jira_base_url="https://old-site.atlassian.net",
            jira_project_key="BS",
            jira_email="user@example.com",
            repo_path=Path(self.temp_dir.name) / "repository",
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


class HttpResponseTests(unittest.TestCase):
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
        handler_type = make_handler(orchestrator, Path("/tmp/web"), 8765)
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

    def test_review_endpoint_forwards_accept_decision_to_the_runner(self):
        run_id = "b" * 32
        orchestrator = Mock()
        orchestrator.runner.update_review.return_value = {
            "id": run_id,
            "status": "completed",
            "review_status": "accepted",
        }
        handler_type = make_handler(orchestrator, Path("/tmp/web"), 8765)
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
        handler_type = make_handler(orchestrator, Path("/tmp/web"), 8765)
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


class RunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = RunStore(Path(self.temp_dir.name) / "runs.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_assignment_waits_for_explicit_approval(self):
        run = self.store.create_run("BS-1", "Example", "github-copilot")
        self.assertEqual("awaiting_approval", run["status"])
        self.assertEqual("pending", run["review_status"])
        self.assertEqual(0, run["include_attachments"])
        self.assertEqual("", run["jira_base_url"])
        self.assertEqual(-1, run["jira_uploaded_revision"])
        self.assertEqual(0, run["jira_upload_format_version"])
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
