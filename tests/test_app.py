import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import (
    AGENTS,
    AgentRunner,
    AppError,
    Config,
    JiraClient,
    RunStore,
    adf_to_text,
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
                },
            }
        )
        self.assertEqual("BS-3", issue["key"])
        self.assertEqual("Unassigned", issue["assignee"])
        self.assertEqual("", issue["description"])


class RunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = RunStore(Path(self.temp_dir.name) / "runs.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_assignment_waits_for_explicit_approval(self):
        run = self.store.create_run("BS-1", "Example", "github-copilot")
        self.assertEqual("awaiting_approval", run["status"])
        self.assertEqual("fix/BS-1", run["branch"])

    def test_prevents_duplicate_active_assignments(self):
        self.store.create_run("BS-1", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.create_run("BS-1", "Example again", "github-copilot")

    def test_only_allows_valid_state_transitions(self):
        run = self.store.create_run("BS-2", "Example", "github-copilot")
        with self.assertRaises(AppError):
            self.store.transition(run["id"], "completed")

    def test_log_is_persisted(self):
        run = self.store.create_run("BS-4", "Example", "github-copilot")
        self.store.append_log(run["id"], "copilot output\n")
        self.assertIn("copilot output", self.store.get_run(run["id"])["log"])
        self.assertNotIn("log", self.store.list_runs()[0])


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

    def test_agent_environment_does_not_inherit_api_tokens(self):
        with patch.dict(
            os.environ,
            {"GITHUB_TOKEN": "should-not-leak", "JIRA_API_TOKEN": "also-secret"},
        ):
            environment = AgentRunner._agent_environment()
        self.assertNotIn("GITHUB_TOKEN", environment)
        self.assertNotIn("JIRA_API_TOKEN", environment)
        self.assertEqual("0", environment["GIT_TERMINAL_PROMPT"])


if __name__ == "__main__":
    unittest.main()
