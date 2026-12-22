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
- After acceptance and passing focused verification, **Push accepted branch**
  commits the reviewed files on the issue branch and pushes it to `origin`.
  This does not create a pull request. The agent itself still cannot commit or
  push. Each later accepted revision must be pushed again before it can be
  built.
- The **Jenkins builds** page can trigger a regular Pipeline or freestyle job,
  which builds the latest revision configured in Jenkins. Selecting a branch
  instead triggers that branch's
  discovered multibranch job. These builds do not require a pull request or a
  Jenkins webhook. Jenkins access is configured with an OS
  keyring token.
- Creating or updating a GitHub pull request is a separate, optional action
  from the accepted run's publishing step. The PR includes the Jira issue key
  and link.
- The dashboard binds to `127.0.0.1`; it does not expose a network listener.

This is an early prototype, not a production service. Accounts provide separate
application profiles, not an OS security boundary: anyone with access to the
local app can register, and all agents run with the same OS user's permissions.
Repositories and external Jira, GitHub, and Jenkins resources can still be
shared. Run it only on a trusted local machine. There is no password recovery,
general Jira issue editing/comments, automated webhook, or worktree cleanup UI.

## Requirements

- Python 3.10 or later (standard library only).
- Git.
- GitHub CLI (`gh`), authenticated with permission to push branches and create
  pull requests, for the explicit publish action.
- GitHub Copilot CLI installed and authenticated for agent runs.
- Jira Cloud API token stored in the local OS keyring.
- On Linux, `secret-tool` from the `libsecret-tools` package.
- Jenkins HTTPS URL, a regular Pipeline or freestyle job, and a Jenkins API
  token with permission to read and build it. A multibranch job is optional.

## Configure

Each account sets its repository, Jira and Jenkins details through **Project
configuration**. These settings and keyring tokens are separate for each
account; process-level Jira, Jenkins and source-repository environment values
are not used as profile defaults. Optional server settings include:

```sh
export SOURCE_BASE_REF="main"
```

Use the Jira site root without `/jira/`, and enter the project key (such as
`BS`), not an issue key. Existing runs retain the repository path recorded
when assigned.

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

Enter a Jira API token (not your Jira password) in your account's configuration
page; the app verifies it and stores it in that account's keyring namespace.

The token needs permission to browse the configured Jira project, create
attachments, and add comments. The app uses Jira REST API v3 with HTTP Basic
authentication (account email + API token).
Treat the token like a password: do not put it directly in command arguments or
share verbose `curl` output, which can expose the `Authorization` header. If a
token is exposed, revoke it and store a replacement in the keyring.

You can also configure credentials in **Project configuration**. Enter the
Jira site URL, project key, account email, and API token in the Jira connection card, then
choose **Verify & Save**. The app validates the token before saving the URL and
project key locally and the token to the OS keyring; the token is never stored
in SQLite, browser storage, logs, or the
configuration response. Leave the token field blank to use the existing
keyring token. Replacing a token through the UI takes effect immediately.

Use the **Jenkins connection** card to enter
the URL, normal job path, optional multibranch job path, username, API token, and,
if the normal job uses a remote build token, its separate job build token.
Then choose **Verify & Save**. The normal job path powers the
normal build. The multibranch path populates the optional branch
dropdown. Supplied paths are checked through their Jenkins API
endpoints. Verification never queues a build and does not prove that the
account has build permission. The URL, job paths, and username are stored in
the local settings database, while tokens are stored only in the OS keyring.
The job build token is scoped to the Jenkins URL and normal job path. Leave
token fields blank to use the existing keyring tokens. The job build token is
visible while entering it but is not displayed again after saving.

The normal build supports Pipeline and freestyle jobs. When a job build token
is configured, LoopRunner sends a POST to the job's `/build?token=...` endpoint;
Jenkins or proxy access logs may record that URL. Use HTTPS for remote Jenkins
servers and avoid sharing or logging the token.

Enter the normal and multibranch job paths as Jenkins segments, for example
`job/folder/job/TestRepoBubbleSort`; do not include the branch segment. The app
uses the regular Pipeline job for the base build. For a selected branch, it
targets the corresponding multibranch child job and safely URL-encodes `/`;
Jenkins must have discovered that branch. Use an HTTPS Jenkins URL; HTTP is
accepted only for localhost. Store the Jenkins API token using the account's
configuration page.

Authenticate GitHub CLI with `gh auth login`, then configure Git to use that
authentication for pushes with `gh auth setup-git`. Git pushes the accepted
branch only after the user explicitly selects **Push accepted branch to
GitHub**. A separate action can create or update its pull request. Open
**Jenkins builds** after searching issues to trigger the default Pipeline or choose a
discovered branch; neither a PR nor a Jenkins webhook is required. LoopRunner
does not push runs with failed focused verification. The
current Bubble Sort `Jenkinsfile` runs the software quality gate only; it does
not define hardware tests. Add and validate a hardware-specific Jenkins
stage/agent before treating a build result as hardware validation.

## Run

```sh
cd /home/basilisk/Project-Dev-Orchestrator
python3 app.py
```

Open <http://127.0.0.1:8765>, create an account with an email and password,
and sign in. Email addresses are not verified; passwords must contain at least
eight characters. Sessions expire after 12 hours or when the server restarts.
There is no password recovery. In **Project configuration**, enter the absolute
path to the local Git checkout in **Source repository** and select
**Verify & Save**. Next verify and save the Jira connection, then the Jenkins
connection with a normal job path. Each section unlocks after the previous
one succeeds. Once configuration is complete, the form locks; select
**Edit configuration** to change it and **Done editing** to lock it again.
**Reset configuration** removes the current account's repository, Jira and
Jenkins settings and saved integration tokens, returning setup to step 01. It
preserves the account, run history, worktrees, branches and other accounts.
Finish or cancel active runs and Jenkins builds before resetting. If keyring
removal fails, some tokens may already be gone; unlock the keyring and retry.
Successful configuration changes require a new issue search.
In **Issue tracking**, enter a JQL expression and select **Search issues**.
A successful search, including one with no results, enables the remaining
pages until the dashboard is reloaded. Then choose an agent and select **Assign**. Open
**Agent runs**, review the selected issue, and choose **Approve & start** to
create its isolated worktree and run Copilot.
For each Jira issue, add a new GoogleTest case whose test name contains its
punctuation-free key followed by an underscore (for example, `BS4_` for
`BS-4`), leaving existing test names intact; only those tagged cases will be
executed by the orchestrator. Review the changed-file list and patch preview in
the run detail, even when the run reports failure. After a successful run,
accept the fix to open the focused publishing step. Push the accepted branch
there if needed; creating a PR is optional and available separately. Open
**Jenkins builds** after the issue search to trigger the base Pipeline or select a
discovered branch, then read the build status on that page. Use **Back to run
details** to return to the patch and logs. The PR title and body identify and
link the Jira issue, allowing Jira/GitHub development integrations to
associate it.

Account records are stored in `~/.local/state/project-dev-orchestrator/accounts.sqlite3`;
each profile's state and logs are stored under its own `users/<account-id>/`
directory there, and worktrees under its own directory in
`~/.local/share/project-dev-orchestrator/worktrees/`. Previous shared
`runs.sqlite3` data is left untouched and is not automatically imported.
Configure `ORCHESTRATOR_STATE_DIR` and `ORCHESTRATOR_WORKTREE_DIR` to change
these paths.

## Validate

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q app.py looprunner tests
```

## Code organization

`app.py` remains the startup entry point. The `looprunner/` package separates
HTTP handling, accounts, persistence, the orchestration workflow, and the Jira
and Jenkins clients. The Jenkins dashboard controller lives in `web/jenkins.js`.
The run workflow and the remaining dashboard code have not yet been split into
smaller components. Integrations are still selected in code; a provider
registry and configurable plug-in support are not yet implemented.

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
  selects **Push accepted branch to GitHub**; pull request creation and Jenkins
  builds are separate user actions.
- Copilot CLI sends prompts and relevant repository context to GitHub Copilot.
- Only GitHub Copilot CLI is implemented in v1. Add other agents through
  explicitly configured adapters rather than arbitrary commands from the UI.
