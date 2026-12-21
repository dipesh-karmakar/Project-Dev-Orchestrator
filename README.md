# Project-Dev-Orchestrator

A localhost-only prototype that lists Jira issues, queues an issue for a local
agent, requires explicit approval before starting it, creates an isolated Git
worktree/branch, and stores the agent's output for the dashboard's per-run log
tabs.

## Current prototype

- Jira Cloud issue search with a user-entered JQL query. No issue search runs
  until the user selects **Execute JQL Query**.
- Jira listing is capped at 1000 issues; narrow the configured project query
  if it exceeds that limit.
- GitHub Copilot CLI adapter. Claude Code is not wired up yet.
- Assigning an issue only queues it. **Approve & start** is a separate action.
- Each issue has a **Share Jira attachments with Copilot? Yes / No** choice;
  **No** is selected by default. When **Yes** is selected, all ticket
  attachments are downloaded after approval and provided as read-only inputs
  outside the issue worktree. Images and PDFs are attached directly to the
  prompt; other files are available through the added input directory. No
  content screening is applied. Runs are limited to 100 attachments, 50 MiB
  per file, and 200 MiB total; exceeding a limit prevents the run from starting.
  Temporary copies are removed when the agent process finishes.
- Approved runs use a separate worktree and a unique branch named
  `fix/<ISSUE-KEY>-agent-<RUN-ID-SHORT>`.
- Starting a fresh issue run archives the latest failed attempt's branch as
  `archive/<ISSUE-KEY>-agent-archive-<RUN-ID-SHORT>` and preserves that
  attempt's worktree and edits before creating the fresh fix branch.
- Completed and failed runs with an available worktree offer **Accept fix** or
  **Request changes**. Acceptance is recorded separately from agent and test
  status; revision feedback appears only after **Request changes** is selected.
  After approval, the agent continues on the same branch and worktree.
- After accepting a fix, **Upload to Jira** attaches an analysis report, the
  focused test output, and the complete text patch to the issue, then adds a
  Jira comment linking all three. The report uses Overview / Executive Summary,
  Introduction & Scope, Body / Analysis, and Conclusion & References sections.
  The button is disabled until acceptance and remains marked uploaded for that
  revision and report format. Uploads are limited to 50 MiB per file and 100 MiB
  total.
- Each run receives only its assigned Jira issue. The agent is instructed not to
  change unrelated issues, and changes outside `src/`, `include/`, and `tests/`
  fail verification.
- Each issue requires a new GoogleTest case whose test name includes the Jira
  key without punctuation followed by an underscore (for example, `BS4_` for
  `BS-4`); existing test cases must not be renamed or removed. The
  orchestrator builds `build/test_runner` and executes only tests matching
  `*BS4_*`; it does not run the full test suite for that issue.
- Agent stdout/stderr is persisted in SQLite and polled by the web UI.
- After a run finishes, **Agent runs** shows changed files and an expandable
  patch preview, including for failed runs. A failed status can still have
  proposed code changes; review the patch and focused test output before using
  them.
- The agent cannot commit or push through the app's CLI permission rules.
- The dashboard binds to `127.0.0.1`; it does not expose a network listener.

This is an early prototype, not a production service. It has no user accounts,
multi-user authorization, general Jira issue editing/comments, PR creation, or
cleanup UI for old worktrees. Jira artifact uploads are limited to the explicit
post-acceptance action described above. Run it only on a trusted local machine.

## Requirements

- Python 3.10 or later (standard library only).
- Git.
- GitHub Copilot CLI installed and authenticated for agent runs.
- Jira Cloud API token stored in the local OS keyring.
- On Linux, `secret-tool` from the `libsecret-tools` package.

## Configure

Set these variables in the same terminal session that you use to start the
dashboard:

```sh
export JIRA_BASE_URL="https://dipeshkarmakar.atlassian.net"
export JIRA_PROJECT_KEY="BS"
export JIRA_EMAIL="your-jira-account@example.com"
export SOURCE_REPO_PATH="/absolute/path/to/TestRepoBubbleSort"
export SOURCE_BASE_REF="main"
```

`JIRA_BASE_URL` is the site root; do not add `/jira/`. `JIRA_PROJECT_KEY` is
the project key (`BS`), not an issue key such as `BS-1`. `SOURCE_REPO_PATH`
must point to the local Bubble Sort Git checkout, not this orchestrator
directory. For the original checkout used during development, that path is
`/home/basilisk/Project_Test_Repo_BubbleSort/TestRepoBubbleSort`. Replace it
with the path on your machine if the checkout is elsewhere.
The dashboard's **Jira site URL** field can change the site at runtime after
verifying access. That selection is saved in the local run-state database and
overrides `JIRA_BASE_URL` on later launches.

The app reads settings from its process environment; it does not load a `.env`
file automatically. If you keep settings in a shell-compatible `.env` file,
load them into the terminal before starting the app:

```sh
set -a
source .env
set +a
```

The Jira token is read from the GNOME Secret Service keyring and is never
written to the repository or run logs. Install the helper on Ubuntu/Debian:

```sh
sudo apt install libsecret-tools
```

Store a Jira API token (not your Jira password) interactively, without putting
it in shell history. First set `JIRA_EMAIL` in this terminal to the email
address used to sign in to Jira. The keyring account must match `JIRA_EMAIL`;
the command uses the variable rather than hard-coding a personal email in this
public repository:

```sh
read -rsp "Jira API token: " JIRA_TOKEN
printf '\n'
printf '%s' "$JIRA_TOKEN" | secret-tool store \
  --label="Project-Dev-Orchestrator Jira token" \
  service project-dev-orchestrator \
  account "$JIRA_EMAIL"
unset JIRA_TOKEN
```

The token needs permission to browse the configured Jira project, create
attachments, and add comments. The app uses Jira REST API v3 with HTTP Basic
authentication (account email + API token).
Treat the token like a password: do not put it directly in command arguments or
share verbose `curl` output, which can expose the `Authorization` header. If a
token is exposed, revoke it and store a replacement in the keyring. The app
validates credentials before searching; restart it after replacing a token
because the Jira client caches credentials for the life of the process.

## Run

```sh
cd /home/basilisk/Project-Dev-Orchestrator
python3 app.py
```

Open <http://127.0.0.1:8765>. Enter a Jira site URL and select
**Connect and Save** to verify and persist the site. The issue list remains
empty until you enter a JQL expression and select **Execute JQL Query**;
To queue an issue, choose an agent and select **Assign**. Open **Agent runs**,
review the selected issue, and choose **Approve & start** to create its
isolated worktree and run Copilot.
For each Jira issue, add a new GoogleTest case whose test name contains its
punctuation-free key followed by an underscore (for example, `BS4_` for
`BS-4`), leaving existing test names intact; only those tagged cases will be
executed by the orchestrator. Review the changed-file list and patch preview in
the run detail, even when the run reports failure.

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
- Jira artifact uploads require explicit user acceptance and a separate
  **Upload to Jira** action. They attach only the generated analysis, focused
  test results, and patch for that accepted run, then add a comment linking
  those attachments.
- The agent is not given all-tools permissions, built-in MCP servers, Git
  commands, or push/commit access. It can read/write its worktree. The
  orchestrator independently builds the test runner and runs only the tests
  tagged for that Jira issue.
- Copilot CLI sends prompts and relevant repository context to GitHub Copilot.
- Only GitHub Copilot CLI is implemented in v1. Add other agents through
  explicitly configured adapters rather than arbitrary commands from the UI.
