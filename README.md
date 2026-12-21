<!--
@file      README.md
@brief     Documents configuration, operation, and limitations of LoopRunner.
@author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
@date      2026-12-21
@version   1.0.0

@details   Provides setup instructions and describes the Jira, GitHub, and
           Jenkins workflow supported by the local dashboard.

@copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
@license   GPL3
-->

# LoopRunner (Highlights the closed-loop workflow)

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
- The dashboard can verify and save a local Git repository path in **Source
  repository**. New assignments record the selected repository; changing the
  setting later does not redirect existing runs. Agents continue to work in
  isolated worktrees outside the source checkout.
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
- After acceptance and passing focused verification, **Publish accepted fix**
  commits the reviewed files on the issue branch, pushes that branch to
  `origin`, and creates or reuses its GitHub pull request with the Jira issue
  key and link. The agent itself still cannot commit or push. Each later
  accepted revision must be published again before it can be built.
- After the accepted revision is published, **Trigger Jenkins build** queues
  the corresponding Jenkins multibranch branch job. The dashboard tracks its
  queue, build URL, result, and exact commit SHA. Status refreshes while that
  run is selected in the dashboard. A Jenkins SUCCESS is accepted only when its
  reported Git SCM revision matches the commit SHA that was published; missing
  or mismatched revision metadata is reported as a failed verification. Jenkins
  access is optional and configured with environment variables and an OS
  keyring token.
- The dashboard binds to `127.0.0.1`; it does not expose a network listener.

This is an early prototype, not a production service. It has no user accounts,
multi-user authorization, general Jira issue editing/comments, automated
webhooks, or cleanup UI for old worktrees. Jira artifact uploads are limited to
the explicit post-acceptance action described above. Run it only on a trusted
local machine.

## Requirements

- Python 3.10 or later (standard library only).
- Git.
- GitHub CLI (`gh`), authenticated with permission to push branches and create
  pull requests, for the explicit publish action.
- GitHub Copilot CLI installed and authenticated for agent runs.
- Jira Cloud API token stored in the local OS keyring.
- On Linux, `secret-tool` from the `libsecret-tools` package.
- Optional: Jenkins HTTPS URL, a multibranch pipeline job, and a Jenkins API
  token with permission to read and build the matching branch job.

## Configure

Set these variables in the same terminal session that you use to start the
dashboard:

```sh
export JIRA_BASE_URL="https://dipeshkarmakar.atlassian.net"
export JIRA_PROJECT_KEY="BS"
export JIRA_EMAIL="your-jira-account@example.com"
export SOURCE_REPO_PATH="/absolute/path/to/TestRepoBubbleSort"
export SOURCE_BASE_REF="main"
export JENKINS_URL="https://jenkins.example.com"
export JENKINS_MULTIBRANCH_JOB_PATH="job/folder/job/TestRepoBubbleSort"
export JENKINS_USERNAME="your-jenkins-user"
```

`JIRA_BASE_URL` is the site root; do not add `/jira/`. `JIRA_PROJECT_KEY` is
the project key (`BS`), not an issue key such as `BS-1`. `SOURCE_REPO_PATH`
is the initial local Git checkout, not this orchestrator directory. It can
instead be entered in the dashboard's **Source repository** field. The
dashboard verifies the path and saves it in the local run-state database;
that saved value overrides the environment variable on later launches.
Existing runs retain the repository path recorded when they were assigned.
For the original checkout used during development, the path is
`/home/basilisk/Project_Test_Repo_BubbleSort/TestRepoBubbleSort`; replace it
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
  --label="LoopRunner Jira token" \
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

Jenkins configuration is optional. `JENKINS_MULTIBRANCH_JOB_PATH` is the
multibranch job path as Jenkins segments, for example
`job/folder/job/TestRepoBubbleSort`; do not include the branch segment. The app
appends the issue branch as the branch job, safely URL-encoding its `/`. Jenkins
must discover the pushed branch before the build can be triggered, and its Git
SCM plugin must expose the checked-out SHA in the build API response. Use an
HTTPS Jenkins URL; HTTP is accepted only for localhost. Store a Jenkins API token
interactively in the OS keyring under the username configured in
`JENKINS_USERNAME`:

```sh
read -rsp "Jenkins API token: " JENKINS_TOKEN
printf '\n'
printf '%s' "$JENKINS_TOKEN" | secret-tool store \
  --label="LoopRunner Jenkins token" \
  service project-dev-orchestrator-jenkins \
  account "$JENKINS_USERNAME"
unset JENKINS_TOKEN
```

Authenticate GitHub CLI with `gh auth login`, then configure Git to use that
authentication for pushes with `gh auth setup-git`. The dashboard uses `gh` to
create or reuse the pull request and Git to push only after the user explicitly
selects **Publish accepted fix**. It does not publish runs with failed focused
verification. Jenkins is separately triggered by the user; the configured job
must build the published branch. The current Bubble Sort `Jenkinsfile` runs the
software quality gate only; it does not define hardware tests. Add and validate
a hardware-specific Jenkins stage/agent before treating a build result as
hardware validation.

## Run

```sh
cd /home/basilisk/Project-Dev-Orchestrator
python3 app.py
```

Open <http://127.0.0.1:8765>. In **Project configuration**, enter the absolute
path to the local Git checkout in **Source repository** and select
**Verify & Save**. Enter a Jira site URL and select **Connect & Save** to verify
and persist the site. In **Issue tracking**, enter a JQL expression and select
**Search issues**; then choose an agent and select **Assign**. Open
**Agent runs**, review the selected issue, and choose **Approve & start** to
create its isolated worktree and run Copilot.
For each Jira issue, add a new GoogleTest case whose test name contains its
punctuation-free key followed by an underscore (for example, `BS4_` for
`BS-4`), leaving existing test names intact; only those tagged cases will be
executed by the orchestrator. Review the changed-file list and patch preview in
the run detail, even when the run reports failure. After a successful run,
accept the fix, publish it as a GitHub pull request, then trigger its Jenkins
branch build from the same run detail. The PR title and body identify and link
the Jira issue, allowing Jira/GitHub development integrations to associate it.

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
  tagged for that Jira issue. Git commits and pushes are performed by the
  orchestrator only after the user explicitly accepts the passing fix and
  selects **Publish accepted fix**.
- Copilot CLI sends prompts and relevant repository context to GitHub Copilot.
- Only GitHub Copilot CLI is implemented in v1. Add other agents through
  explicitly configured adapters rather than arbitrary commands from the UI.
