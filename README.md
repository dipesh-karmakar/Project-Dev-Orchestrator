# Project-Dev-Orchestrator

A localhost-only prototype that lists Jira issues, queues an issue for a local
agent, requires explicit approval before starting it, creates an isolated Git
worktree/branch, and stores the agent's output for the dashboard's per-run log
tabs.

## Current prototype

- Jira Cloud issue listing for one configured project.
- Jira listing is capped at 1000 issues; narrow the configured project query
  if it exceeds that limit.
- GitHub Copilot CLI adapter. Claude Code is not wired up yet.
- Assigning an issue only queues it. **Approve & start** is a separate action.
- Approved runs use a separate worktree and a branch named `fix/<ISSUE-KEY>`.
- Agent stdout/stderr is persisted in SQLite and polled by the web UI.
- The agent cannot commit or push through the app's CLI permission rules.
- The dashboard binds to `127.0.0.1`; it does not expose a network listener.

This is an early prototype, not a production service. It has no user accounts,
multi-user authorization, Jira write-back, PR creation, or cleanup UI for old
worktrees. Run it only on a trusted local machine.

## Requirements

- Python 3.10 or later (standard library only).
- Git.
- GitHub Copilot CLI installed and authenticated for agent runs.
- Jira Cloud API token stored in the local OS keyring.
- On Linux, `secret-tool` from the `libsecret-tools` package.

## Configure

Set the connection settings in your shell:

```sh
export JIRA_BASE_URL="https://your-site.atlassian.net"
export JIRA_PROJECT_KEY="BS"
export JIRA_EMAIL="your-jira-account@example.com"
export SOURCE_REPO_PATH="/absolute/path/to/your/source/repository"
export SOURCE_BASE_REF="main"
```

The Jira token is read from the GNOME Secret Service keyring and is never
written to the repository or run logs. Install the helper on Ubuntu/Debian:

```sh
sudo apt install libsecret-tools
```

Store the token interactively, without putting it in shell history:

```sh
read -rsp "Jira API token: " JIRA_TOKEN
printf '\n'
printf '%s' "$JIRA_TOKEN" | secret-tool store \
  --label="Project-Dev-Orchestrator Jira token" \
  service project-dev-orchestrator \
  account "$JIRA_EMAIL"
unset JIRA_TOKEN
```

The token needs permission to browse the configured Jira project. The app uses
Jira REST API v3 with HTTP Basic authentication (account email + API token).

## Run

```sh
cd /home/basilisk/Project-Dev-Orchestrator
python3 app.py
```

Open <http://127.0.0.1:8765>. To queue an issue, choose an agent and select
**Assign**. Open **Agent runs**, review the selected issue, and choose
**Approve & start** to create its worktree and run Copilot.

Runtime state and logs are stored outside the source repository under
`~/.local/state/project-dev-orchestrator/runs.sqlite3`. Worktrees are stored
under `~/.local/share/project-dev-orchestrator/worktrees/`. Configure
`ORCHESTRATOR_STATE_DIR` and `ORCHESTRATOR_WORKTREE_DIR` to change these paths.

## Validate

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile app.py tests/test_app.py
```

## Security notes

- This app intentionally supports only a local loopback listener.
- Mutating API endpoints require a same-origin browser request.
- Jira issue text is treated as untrusted input and inserted into the page as
  text, not HTML.
- The agent is not given all-tools permissions, built-in MCP servers, Git
  commands, or push/commit access. It can read/write its worktree and run the
  project's `make test` command after the user approves a run.
- Copilot CLI sends prompts and relevant repository context to GitHub Copilot.
- Only GitHub Copilot CLI is implemented in v1. Add other agents through
  explicitly configured adapters rather than arbitrary commands from the UI.
