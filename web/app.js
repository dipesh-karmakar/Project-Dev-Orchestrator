/**
 * @file      app.js
 * @brief     Implements LoopRunner dashboard navigation and interactions.
 * @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
 * @date      2026-12-21
 * @version   1.0.0
 *
 * @details   Handles project configuration, Jira issue tracking, and the
 *            approval-gated agent run review interface.
 *
 * @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
 * @license   GPL3
 */

"use strict";

const JIRA_ARTIFACT_FORMAT_VERSION = 2;
const state = {
  issues: [],
  runs: [],
  selectedRunId: null,
  activeView: "project",
  jql: null,
  attachmentChoices: new Map(),
  runDetailModes: new Map(),
  jenkinsPipelineBuildsConfigured: false,
  jenkinsBranchBuildsConfigured: false,
  jenkinsBranches: [],
  jenkinsBuilds: [],
  repoConfigured: false,
  verifiedSetup: { repository: false, jira: false, jenkins: false },
  setupDirty: { repository: false, jira: false, jenkins: false },
  setupLoaded: false,
  editingSetup: false,
  savingSetup: false,
  issueSearchSucceeded: false,
  signedIn: false,
};
const authView = document.querySelector("#auth-view");
const authForm = document.querySelector("#auth-form");
const authTitle = document.querySelector("#auth-title");
const authEmail = document.querySelector("#auth-email");
const authPassword = document.querySelector("#auth-password");
const authConfirm = document.querySelector("#auth-confirm");
const authConfirmGroup = document.querySelector("#auth-confirm-group");
const authSubmit = document.querySelector("#auth-submit");
const authSwitch = document.querySelector("#auth-switch");
const authStatus = document.querySelector("#auth-status");
const accountControls = document.querySelector("#account-controls");
const accountEmail = document.querySelector("#account-email");
const dashboard = document.querySelector("#dashboard");
let registering = false;
const issueRows = document.querySelector("#issue-rows");
const notice = document.querySelector("#notice");
const jiraUrlForm = document.querySelector("#jira-url-form");
const jiraUrlInput = document.querySelector("#jira-base-url");
const jiraProjectKeyInput = document.querySelector("#jira-project-key");
const jiraEmailInput = document.querySelector("#jira-email");
const jiraTokenInput = document.querySelector("#jira-api-token");
const jiraUrlSubmit = document.querySelector("#jira-url-submit");
const jiraUrlStatus = document.querySelector("#jira-url-status");
const jenkinsForm = document.querySelector("#jenkins-form");
const jenkinsUrlInput = document.querySelector("#jenkins-url");
const jenkinsPipelineJobPathInput = document.querySelector("#jenkins-pipeline-job-path");
const jenkinsJobPathInput = document.querySelector("#jenkins-job-path");
const jenkinsUsernameInput = document.querySelector("#jenkins-username");
const jenkinsTokenInput = document.querySelector("#jenkins-api-token");
const jenkinsBuildTokenInput = document.querySelector("#jenkins-build-token");
const jenkinsSubmit = document.querySelector("#jenkins-submit");
const jenkinsStatus = document.querySelector("#jenkins-status");
const jqlForm = document.querySelector("#jql-form");
const jqlInput = document.querySelector("#jql-query");
const jqlSubmit = document.querySelector("#jql-submit");
const jqlStatus = document.querySelector("#jql-status");
const repoForm = document.querySelector("#repo-form");
const repoPathInput = document.querySelector("#source-repo-path");
const repoSubmit = document.querySelector("#repo-submit");
const repoStatus = document.querySelector("#repo-status");
const repoFields = document.querySelector("#repo-fields");
const jiraFields = document.querySelector("#jira-fields");
const jenkinsFields = document.querySelector("#jenkins-fields");
const setupComplete = document.querySelector("#setup-complete");
const editConfiguration = document.querySelector("#edit-configuration");
const finishConfiguration = document.querySelector("#finish-configuration");
const resetConfiguration = document.querySelector("#reset-configuration");
const resetConfigurationStatus = document.querySelector("#reset-configuration-status");
const runTabs = document.querySelector("#run-tabs");
const runDetail = document.querySelector("#run-detail");
const jenkinsBuildTarget = document.querySelector("#jenkins-build-target");
const jenkinsBuildTrigger = document.querySelector("#jenkins-build-trigger");
const jenkinsBuildStatus = document.querySelector("#jenkins-build-status");
const jenkinsNormalTrigger = document.querySelector("#jenkins-normal-trigger");
const jenkinsNormalStatus = document.querySelector("#jenkins-normal-status");
let runDetailRequest = 0;
let pendingRunDetail = null;
let jenkinsStatusRefreshPending = false;
let manualBuildsRefreshPending = false;
let manualBuildTriggerPending = false;
let jenkinsBranchesLoaded = false;
let jenkinsBranchesError = "";
let jenkinsPageError = "";
let jenkinsTriggerError = "";
let jenkinsTriggerErrorTarget = "";
let issueQueryVersion = 0;
let jiraUrlSaved = false;
let jiraSettingsLoaded = false;
let jenkinsSettingsLoaded = false;
let repoSettingsLoaded = false;
let setupRevision = 0;

function text(value) {
  return typeof value === "string" ? value : "";
}

function setNotice(message) {
  notice.textContent = message;
  notice.hidden = !message;
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    cache: "no-store",
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  const body = await response.json();
  if (response.status === 401 && state.signedIn && !path.startsWith("/api/auth/")) {
    window.location.reload();
  }
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
  return body;
}

function startDashboard(email) {
  state.signedIn = true;
  accountEmail.textContent = email;
  authView.hidden = true;
  accountControls.hidden = false;
  dashboard.hidden = false;
  void refresh();
  window.setInterval(refresh, 3000);
}

authSwitch.addEventListener("click", () => {
  registering = !registering;
  authTitle.textContent = registering ? "Create account" : "Sign in";
  authSubmit.textContent = registering ? "Create account" : "Sign in";
  authSwitch.textContent = registering ? "Already have an account? Sign in" : "Create an account";
  authConfirmGroup.hidden = !registering;
  authConfirm.required = registering;
  authPassword.minLength = registering ? 8 : 0;
  authPassword.autocomplete = registering ? "new-password" : "current-password";
  authPassword.value = "";
  authConfirm.value = "";
  authStatus.textContent = "";
  authStatus.classList.remove("error");
});

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (registering && authPassword.value !== authConfirm.value) {
    authStatus.textContent = "Passwords do not match.";
    authStatus.classList.add("error");
    return;
  }
  authSubmit.disabled = true;
  authSwitch.disabled = true;
  authStatus.classList.remove("error");
  authStatus.textContent = registering ? "Creating account…" : "Signing in…";
  try {
    const result = await api(registering ? "/api/auth/register" : "/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email: authEmail.value.trim(), password: authPassword.value }),
    });
    authPassword.value = "";
    authConfirm.value = "";
    startDashboard(result.email);
  } catch (error) {
    authStatus.textContent = error.message;
    authStatus.classList.add("error");
  } finally {
    authSubmit.disabled = false;
    authSwitch.disabled = false;
  }
});

document.querySelector("#sign-out").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
    window.location.reload();
  } catch (error) {
    document.querySelector("#account-status").textContent = error.message;
  }
});

async function initializeSession() {
  try {
    const result = await api("/api/auth/session");
    if (result.authenticated) startDashboard(result.email);
    else {
      authForm.hidden = false;
      authStatus.textContent = "";
    }
  } catch (error) {
    authStatus.textContent = `Unable to check your session: ${error.message} Reload the page to retry.`;
    authStatus.classList.add("error");
  }
}

function showView(name) {
  const tab = document.querySelector(`.tab[data-view="${name}"]`);
  if (!tab || tab.disabled) return;
  state.activeView = name;
  document.querySelectorAll(".tab").forEach((tab) => {
    const active = tab.dataset.view === name;
    tab.classList.toggle("active", active);
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
  document.querySelector("#project-view").hidden = name !== "project";
  document.querySelector("#issues-view").hidden = name !== "issues";
  document.querySelector("#runs-view").hidden = name !== "runs";
  document.querySelector("#jenkins-view").hidden = name !== "jenkins";
  if (name === "jenkins") {
    void loadJenkinsPage();
  }
}

function renderSetup() {
  const ready = (name) => state.verifiedSetup[name] && !state.setupDirty[name];
  const repoReady = ready("repository");
  const jiraReady = repoReady && ready("jira");
  const complete = jiraReady && ready("jenkins");
  const locked = state.setupLoaded && complete && !state.editingSetup && !state.savingSetup;
  repoFields.disabled = locked || state.savingSetup;
  jiraFields.disabled = locked || state.savingSetup || !repoReady;
  jenkinsFields.disabled = locked || state.savingSetup || !jiraReady;
  setupComplete.hidden = !locked;
  finishConfiguration.hidden = !state.editingSetup;
  finishConfiguration.disabled = !complete || state.savingSetup;
  resetConfiguration.disabled = state.savingSetup;
  document.querySelector('.tab[data-view="issues"]').disabled = !locked;
  document.querySelector('.tab[data-view="runs"]').disabled = !locked || !state.issueSearchSucceeded;
  document.querySelector('.tab[data-view="jenkins"]').disabled = !locked || !state.issueSearchSucceeded;
  if (state.activeView !== "project" && document.querySelector(`.tab[data-view="${state.activeView}"]`).disabled) {
    showView("project");
  }
}

function resetIssueSearch() {
  state.issueSearchSucceeded = false;
  state.jql = null;
  state.issues = [];
  state.attachmentChoices.clear();
  issueQueryVersion += 1;
  jqlSubmit.disabled = false;
  jqlStatus.textContent = "Configuration updated. Search issues to continue.";
  renderIssues();
}

function renderIssues() {
  issueRows.replaceChildren();
  if (state.issues.length === 0) {
    const row = element("tr");
    const message = state.jql === null
      ? "Enter a JQL query and execute it to load issues."
      : "No Jira issues matched this JQL query.";
    const cell = element("td", "empty", message);
    cell.colSpan = 6;
    row.append(cell);
    issueRows.append(row);
    return;
  }
  for (const issue of state.issues) {
    const row = element("tr");
    const keyCell = element("td");
    keyCell.append(element("span", "issue-key", text(issue.key)));
    const summaryCell = element("td", "issue-summary", text(issue.summary));
    summaryCell.append(element("span", "subtle", `${text(issue.type)} · ${text(issue.priority)}`));
    const statusCell = element("td", "", text(issue.status));
    const assigneeCell = element("td", "", text(issue.assignee));
    const runCell = element("td");
    if (issue.run) {
      const badge = element("span", `run-state ${text(issue.run.status)}`, text(issue.run.status).replaceAll("_", " "));
      runCell.append(badge);
    } else {
      runCell.append(element("span", "subtle", "Not assigned"));
    }
    const actionCell = element("td");
    const controls = element("div", "assign-cell");
    const select = document.createElement("select");
    select.setAttribute("aria-label", `Agent for ${text(issue.key)}`);
    const copilot = document.createElement("option");
    copilot.value = "github-copilot";
    copilot.textContent = "GitHub Copilot CLI";
    select.append(copilot);
    const attachmentChoice = element("fieldset", "attachment-choice");
    attachmentChoice.append(
      element("legend", "", "Share Jira attachments with Copilot?"),
    );
    const attachmentChoiceKey = text(issue.key);
    const attachmentGroup = `attachments-${attachmentChoiceKey}`;
    const noLabel = element("label", "attachment-option");
    const noRadio = document.createElement("input");
    noRadio.type = "radio";
    noRadio.name = attachmentGroup;
    noRadio.value = "no";
    noLabel.append(noRadio, document.createTextNode("No"));
    const yesLabel = element("label", "attachment-option");
    const yesRadio = document.createElement("input");
    yesRadio.type = "radio";
    yesRadio.name = attachmentGroup;
    yesRadio.value = "yes";
    yesLabel.append(yesRadio, document.createTextNode("Yes"));
    const assign = element("button", "assign", "Assign");
    assign.type = "button";
    assign.disabled = Boolean(issue.run && ["awaiting_approval", "running"].includes(issue.run.status));
    const includeAttachments = assign.disabled
      ? Boolean(issue.run.include_attachments)
      : state.attachmentChoices.get(attachmentChoiceKey) ?? false;
    state.attachmentChoices.set(attachmentChoiceKey, includeAttachments);
    noRadio.checked = !includeAttachments;
    yesRadio.checked = includeAttachments;
    noRadio.addEventListener("change", () => {
      if (noRadio.checked) state.attachmentChoices.set(attachmentChoiceKey, false);
    });
    yesRadio.addEventListener("change", () => {
      if (yesRadio.checked) state.attachmentChoices.set(attachmentChoiceKey, true);
    });
    attachmentChoice.append(
      noLabel,
      yesLabel,
      element("small", "attachment-help", "All ticket files are shared after approval; file limits apply."),
    );
    if (assign.disabled) {
      noRadio.disabled = true;
      yesRadio.disabled = true;
    }
    assign.addEventListener("click", async () => {
      assign.disabled = true;
      try {
        const result = await api("/api/runs", {
          method: "POST",
          body: JSON.stringify({
            issueKey: issue.key,
            summary: issue.summary,
            agent: select.value,
            includeAttachments: yesRadio.checked,
          }),
        });
        state.selectedRunId = result.run.id;
        setNotice(
          `${issue.key} assigned. ${
            yesRadio.checked ? "Attachments will be shared." : "Attachments will not be shared."
          } Review the run, then approve it before the agent starts.`,
        );
        await refresh();
        showView("runs");
      } catch (error) {
        setNotice(error.message);
        assign.disabled = false;
      }
    });
    controls.append(attachmentChoice, select, assign);
    actionCell.append(controls);
    row.append(keyCell, summaryCell, statusCell, assigneeCell, runCell, actionCell);
    issueRows.append(row);
  }
}

function renderRuns() {
  document.querySelector("#run-count").textContent = String(state.runs.length);
  runTabs.replaceChildren();
  if (state.runs.length === 0) {
    state.selectedRunId = null;
    runDetailRequest += 1;
    pendingRunDetail = null;
    runDetail.dataset.runId = "";
    runDetail.dataset.updatedAt = "";
    runDetail.replaceChildren(element("p", "empty", "Assign an issue to see its run here."));
    return;
  }
  if (!state.runs.some((run) => run.id === state.selectedRunId)) {
    state.selectedRunId = state.runs[0].id;
  }
  for (const run of state.runs) {
    const button = element(
      "button",
      `run-tab${run.id === state.selectedRunId ? " active" : ""}`,
      `${text(run.issue_key)} · ${text(run.status).replaceAll("_", " ")}`,
    );
    button.type = "button";
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(run.id === state.selectedRunId));
    button.addEventListener("click", () => {
      state.selectedRunId = run.id;
      renderRuns();
    });
    runTabs.append(button);
  }
  const selected = state.runs.find((run) => run.id === state.selectedRunId);
  if (!selected) return;
  if (runDetail.dataset.runId !== selected.id) {
    renderRunDetail(selected);
    if (state.activeView === "runs") loadRunDetail(selected.id, selected.updated_at);
  } else if (state.activeView === "runs" && (
    runDetail.dataset.updatedAt !== selected.updated_at
    || ["queued", "running"].includes(selected.jenkins_status)
  )) {
    loadRunDetail(selected.id, selected.updated_at);
  }
}

async function loadRunDetail(runId, updatedAt) {
  const version = `${runId}:${updatedAt}`;
  if (pendingRunDetail === version) return;
  pendingRunDetail = version;
  const request = ++runDetailRequest;
  try {
    const result = await api(`/api/runs/${encodeURIComponent(runId)}`);
    if (request === runDetailRequest && state.selectedRunId === runId) {
      const currentRun = state.runs.find((run) => run.id === runId);
      if (currentRun && currentRun.updated_at !== updatedAt) return;
      renderRunDetail(result.run);
    }
  } catch (error) {
    if (request === runDetailRequest && state.selectedRunId === runId) {
      runDetail.replaceChildren(element("p", "notice", error.message));
    }
  } finally {
    if (pendingRunDetail === version) pendingRunDetail = null;
  }
}

function renderRunDetail(run) {
  const previousOutput = runDetail.querySelector(".log-output");
  const sameRun = previousOutput?.dataset.runId === run?.id;
  const previousScrollTop = sameRun ? previousOutput.scrollTop : 0;
  const followLog = !sameRun
    || previousOutput.scrollHeight - previousOutput.scrollTop - previousOutput.clientHeight <= 12;
  runDetail.replaceChildren();
  if (!run) return;
  if (
    run.review_status === "accepted"
    && state.runDetailModes.get(run.id) !== "details"
  ) {
    renderPublishStep(run);
    return;
  }
  const header = element("div", "run-head");
  header.append(element("h3", "", `${text(run.issue_key)} — ${text(run.issue_summary)}`));
  header.append(element("span", `run-state ${text(run.status)}`, text(run.status).replaceAll("_", " ")));
  if (run.status === "awaiting_approval") {
    const approve = element("button", "approve", "Approve & start");
    approve.type = "button";
    approve.addEventListener("click", async () => {
      const target = run.worktree
        ? `continue in the existing worktree on branch ${run.branch}`
        : "edit a separate worktree";
      if (!window.confirm(`Start GitHub Copilot CLI for ${run.issue_key}? It will ${target}.`)) return;
      approve.disabled = true;
      try {
        const result = await api(`/api/runs/${encodeURIComponent(run.id)}/approve`, { method: "POST" });
        state.selectedRunId = result.run.id;
        setNotice(`Agent started in branch ${result.run.branch}.`);
        await refresh();
      } catch (error) {
        setNotice(error.message);
        approve.disabled = false;
      }
    });
    header.append(approve);
  }
  const meta = element(
    "p",
    "run-meta",
    `${text(run.agent)}${run.source_repo_path ? ` · repo ${text(run.source_repo_path)}` : ""} · branch ${text(run.branch)}${run.worktree ? ` · ${text(run.worktree)}` : ""}`,
  );
  const review = element("section", "change-review");
  review.append(element("h4", "", "Agent changes"));
  const changes = run.changes;
  if (!changes) {
    review.append(element("p", "subtle", "Change review will be available when the agent run finishes."));
  } else if (changes.unavailableReason) {
    review.append(element("p", "subtle", changes.unavailableReason));
  } else if (changes.files.length === 0) {
    review.append(element("p", "subtle", "No file changes were found in this run's worktree."));
  } else {
    const testMessage = changes.testFilter
      ? `Tests selected: ${changes.testFilter}.`
      : "The focused test filter was not recorded for this run; see the log output.";
    let outcome = "Review the changes left in this run's isolated worktree.";
    if (run.status === "failed") {
      outcome = "The run failed, but it left proposed changes in its isolated worktree. Review them before using them.";
    } else if (run.status === "completed") {
      outcome = changes.testFilter
        ? `Focused verification passed for GoogleTest filter ${changes.testFilter}.`
        : "The run completed, but its focused test filter was not recorded.";
    } else if (run.status === "awaiting_approval") {
      outcome = "This revision is waiting for approval and will continue in the existing worktree.";
    }
    review.append(element("p", "subtle", outcome));
    review.append(element("p", "subtle", `Changed files: ${changes.files.length}. ${testMessage}`));
    const fileList = element("ul", "change-files");
    for (const file of changes.files) {
      fileList.append(element("li", "", `${file.status} ${file.path}`));
    }
    review.append(fileList);
    if (changes.outOfScope.length > 0) {
      review.append(element("p", "notice", `Out-of-scope changes: ${changes.outOfScope.join(", ")}`));
    }
    if (changes.diff) {
      const details = document.createElement("details");
      details.className = "change-diff";
      details.append(element("summary", "", "Review proposed patch"));
      details.append(element("pre", "change-diff-output", changes.diff));
      if (changes.diffTruncated) {
        details.append(element("p", "subtle", "Patch preview truncated; inspect the worktree for the complete diff."));
      }
      review.append(details);
    }
  }
  if (["completed", "failed"].includes(run.status) && run.worktree) {
    const reviewActions = element("section", "review-actions");
    reviewActions.append(element("h4", "", "Review decision"));
    const decisionStatus = element("p", "review-status");
    decisionStatus.setAttribute("role", "status");
    decisionStatus.setAttribute("aria-live", "polite");

    if (run.review_status === "accepted") {
      decisionStatus.textContent = "Fix accepted. Agent and test results remain unchanged.";
      const continueToPublish = element("button", "primary", "Continue to publishing");
      continueToPublish.type = "button";
      continueToPublish.addEventListener("click", () => {
        state.runDetailModes.set(run.id, "publish");
        renderRunDetail(run);
      });
      const alreadyUploaded =
        Number(run.jira_uploaded_revision) === Number(run.revision_count)
        && Number(run.jira_upload_format_version) >= JIRA_ARTIFACT_FORMAT_VERSION;
      const upload = element(
        "button",
        "secondary",
        alreadyUploaded ? "Uploaded to Jira" : "Upload to Jira",
      );
      upload.type = "button";
      upload.disabled = alreadyUploaded;
      if (!alreadyUploaded) {
        upload.addEventListener("click", async () => {
          upload.disabled = true;
          upload.textContent = "Uploading…";
          try {
            const result = await api(`/api/runs/${encodeURIComponent(run.id)}/upload`, {
              method: "POST",
            });
            await refresh();
            setNotice(
              `Uploaded ${result.uploaded_files.length} artifacts and added Jira comment ${result.comment_id} for ${run.issue_key}.`,
            );
          } catch (error) {
            setNotice(error.message);
            upload.disabled = false;
            upload.textContent = "Upload to Jira";
          }
        });
      }
      const reopen = element("button", "secondary", "Reopen review");
      reopen.type = "button";
      reopen.addEventListener("click", () => updateReviewDecision(run, "reopen", reopen));
      const options = element("div", "review-options");
      const publishing = element("div", "review-option");
      publishing.append(
        element("h5", "", "Publishing"),
        element(
          "p", "",
          run.status === "completed"
            ? "Continue to push the accepted branch or manage the pull request."
            : "View the publishing requirements for this run.",
        ),
        continueToPublish,
      );
      const jira = element("div", "review-option");
      jira.append(
        element("h5", "", "Jira artifacts"),
        element("p", "", "Upload the analysis, test results and patch to this issue."),
        upload,
      );
      options.append(publishing, jira);
      const reviewReset = element("div", "review-reset");
      reviewReset.append(element("p", "", "Need to make further changes?"), reopen);
      reviewActions.append(decisionStatus, options, reviewReset);
    } else {
      decisionStatus.textContent =
        "Choose whether to accept this fix or request a revision. Accepting enables artifact upload to Jira.";
      const accept = element("button", "approve", "Accept fix");
      accept.type = "button";
      accept.addEventListener("click", () => updateReviewDecision(run, "accept", accept));
      const requestChanges = element("button", "secondary", "Request changes");
      requestChanges.type = "button";
      const upload = element("button", "secondary", "Upload to Jira");
      upload.type = "button";
      upload.disabled = true;
      upload.title = "Accept this fix to enable the Jira upload.";

      const form = element("form", "revision-form");
      form.id = `revision-form-${run.id}`;
      form.hidden = true;
      requestChanges.setAttribute("aria-controls", form.id);
      requestChanges.setAttribute("aria-expanded", "false");
      const label = element("label", "", "What should change?");
      const feedback = document.createElement("textarea");
      feedback.id = `revision-feedback-${run.id}`;
      feedback.name = "feedback";
      feedback.maxLength = 4000;
      feedback.required = true;
      feedback.rows = 4;
      feedback.setAttribute("aria-describedby", `revision-help-${run.id}`);
      label.htmlFor = feedback.id;
      const help = element(
        "p",
        "subtle",
        "After approval, the agent will continue on this same branch and worktree.",
      );
      help.id = `revision-help-${run.id}`;
      const submit = element("button", "approve", "Send revision request");
      submit.type = "submit";
      const cancel = element("button", "secondary", "Cancel");
      cancel.type = "button";
      const formStatus = element("p", "revision-status");
      formStatus.setAttribute("role", "status");
      formStatus.setAttribute("aria-live", "polite");
      form.append(label, feedback, help, submit, cancel, formStatus);

      requestChanges.addEventListener("click", () => {
        requestChanges.hidden = true;
        requestChanges.setAttribute("aria-expanded", "true");
        form.hidden = false;
        feedback.focus();
      });
      cancel.addEventListener("click", () => {
        form.reset();
        formStatus.textContent = "";
        form.hidden = true;
        requestChanges.hidden = false;
        requestChanges.setAttribute("aria-expanded", "false");
        requestChanges.focus();
      });
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const instructions = feedback.value.trim();
        if (!instructions) {
          formStatus.textContent = "Enter revision instructions before submitting.";
          feedback.focus();
          return;
        }
        submit.disabled = true;
        formStatus.textContent = "Submitting revision request…";
        try {
          const result = await api(`/api/runs/${encodeURIComponent(run.id)}/revise`, {
            method: "POST",
            body: JSON.stringify({ feedback: instructions }),
          });
          state.selectedRunId = result.run.id;
          await refresh();
          setNotice("Revision requested. Approve it to continue in the same worktree.");
        } catch (error) {
          formStatus.textContent = error.message;
          submit.disabled = false;
        }
      });

      const options = element("div", "review-options");
      const acceptance = element("div", "review-option");
      acceptance.append(
        element("h5", "", "Accept the fix"),
        element("p", "", "Accept the review and continue to the next step."),
        accept,
      );
      const revision = element("div", "review-option");
      revision.append(
        element("h5", "", "Request a revision"),
        element("p", "", "Ask the agent to make further changes before accepting."),
        requestChanges,
        form,
      );
      options.append(acceptance, revision);
      const jira = element("div", "review-reset");
      jira.append(element("p", "", "Jira upload becomes available after acceptance."), upload);
      reviewActions.append(decisionStatus, options, jira);
    }
    review.append(reviewActions);
  }
  const output = element("pre", "log-output", text(run.log) || "Waiting for output…");
  output.setAttribute("aria-label", `Log output for ${text(run.issue_key)}`);
  output.dataset.runId = run.id;
  const outputSection = element("section", "run-output");
  outputSection.append(element("h4", "", "Run output"), output);
  runDetail.append(header, meta, review, outputSection);
  runDetail.dataset.runId = run.id;
  runDetail.dataset.updatedAt = run.updated_at || "";
  output.scrollTop = followLog
    ? output.scrollHeight
    : Math.min(previousScrollTop, output.scrollHeight - output.clientHeight);
}

function branchPushed(run) {
  return Number(run.github_published_revision) === Number(run.revision_count)
    && /^[0-9a-f]{40,64}$/i.test(text(run.github_commit_sha));
}

async function pushAcceptedBranch(run, button) {
  if (!window.confirm(
    `Push the accepted ${run.issue_key} branch ${run.branch} to GitHub? This commits and pushes the reviewed files. It does not create a pull request.`,
  )) return;
  button.disabled = true;
  button.textContent = "Pushing branch…";
  try {
    const result = await api(`/api/runs/${encodeURIComponent(run.id)}/publish`, {
      method: "POST",
    });
    await refresh();
    setNotice(`Pushed ${run.issue_key} at ${text(result.run.github_commit_sha).slice(0, 12)}. Jenkins can be triggered from Jenkins builds; creating a pull request is optional.`);
  } catch (error) {
    setNotice(error.message);
    button.disabled = false;
    button.textContent = branchPushed(run)
      ? "Branch already pushed"
      : "Push accepted branch to GitHub";
  }
}

async function createGithubPullRequest(run, button) {
  if (!window.confirm(
    `Create or update a GitHub pull request for ${run.issue_key} from branch ${run.branch}?`,
  )) return;
  button.disabled = true;
  button.textContent = "Creating pull request…";
  try {
    const result = await api(`/api/runs/${encodeURIComponent(run.id)}/pull-request`, {
      method: "POST",
    });
    await refresh();
    setNotice(`GitHub pull request created or updated for ${run.issue_key}.`);
    const latestRun = state.runs.find((item) => item.id === run.id) || result.run;
    if (state.selectedRunId === run.id) renderRunDetail(latestRun);
  } catch (error) {
    setNotice(error.message);
    button.disabled = false;
    button.textContent = "Create GitHub pull request";
  }
}

async function loadJenkinsBranches() {
  const selectedBranch = jenkinsBuildTarget.value;
  const baseOption = element("option", "", "Select a branch");
  baseOption.value = "";
  jenkinsBuildTarget.replaceChildren(baseOption);
  if (!state.jenkinsBranchBuildsConfigured) {
    state.jenkinsBranches = [];
    jenkinsBranchesLoaded = true;
    jenkinsBranchesError = "";
    renderManualJenkinsStatus();
    return;
  }
  try {
    const result = await api("/api/jenkins/branches");
    state.jenkinsBranches = result.branches;
    for (const branch of state.jenkinsBranches) {
      const option = element("option", "", branch);
      option.value = branch;
      jenkinsBuildTarget.append(option);
    }
    if (state.jenkinsBranches.includes(selectedBranch)) {
      jenkinsBuildTarget.value = selectedBranch;
    }
    jenkinsBranchesLoaded = true;
    jenkinsBranchesError = "";
    renderManualJenkinsStatus();
  } catch (error) {
    jenkinsBranchesLoaded = false;
    jenkinsBranchesError = error.message;
    renderManualJenkinsStatus();
  }
}

async function refreshManualJenkinsBuilds() {
  if (manualBuildsRefreshPending) return;
  manualBuildsRefreshPending = true;
  try {
    const result = await api("/api/jenkins/builds");
    state.jenkinsBuilds = result.builds;
    jenkinsPageError = "";
    renderManualJenkinsStatus();
  } catch (error) {
    jenkinsPageError = error.message;
    renderManualJenkinsStatus();
  } finally {
    manualBuildsRefreshPending = false;
  }
}

async function loadJenkinsPage() {
  if (!jenkinsBranchesLoaded) await loadJenkinsBranches();
  await refreshManualJenkinsBuilds();
}

function renderManualJenkinsStatus() {
  const branch = jenkinsBuildTarget.value;
  renderJenkinsTargetStatus("pipeline", "", jenkinsNormalTrigger, jenkinsNormalStatus);
  renderJenkinsTargetStatus("branch", branch, jenkinsBuildTrigger, jenkinsBuildStatus);
}

function renderJenkinsTargetStatus(target, branch, button, status) {
  const selectedBuild = state.jenkinsBuilds.find(
    (build) => build.target === target && (target !== "branch" || build.branch === branch),
  );
  const configured = target === "pipeline"
    ? state.jenkinsPipelineBuildsConfigured
    : state.jenkinsBranchBuildsConfigured && Boolean(branch);
  const isBuilding = Boolean(
    selectedBuild && ["queued", "running"].includes(selectedBuild.status),
  );
  button.disabled = !configured || isBuilding || manualBuildTriggerPending;
  if (jenkinsTriggerError && jenkinsTriggerErrorTarget === target) {
    status.textContent = jenkinsTriggerError;
    return;
  }
  if (manualBuildTriggerPending) {
    status.textContent = "Queueing Jenkins build…";
    return;
  }
  if (jenkinsPageError) {
    status.textContent = jenkinsPageError;
    return;
  }
  if (target === "branch" && jenkinsBranchesError) {
    status.textContent = jenkinsBranchesError;
    return;
  }
  if (!configured) {
    status.textContent = target === "pipeline"
      ? "Configure a Jenkins job path to enable normal builds."
      : "Choose an available branch or configure a multibranch job path.";
    return;
  }
  if (!selectedBuild) {
    status.textContent = "No build started.";
    return;
  }
  const result = text(selectedBuild.result);
  if (selectedBuild.status === "queued") {
    status.textContent = "Build queued.";
  } else if (selectedBuild.status === "running") {
    status.textContent = "Build running.";
  } else if (selectedBuild.status === "completed") {
    status.textContent = result === "SUCCESS"
      ? "Build succeeded."
      : `Build completed: ${result || "unknown result"}.`;
  } else if (selectedBuild.status === "cancelled") {
    status.textContent = "Build cancelled.";
  } else {
    status.textContent = `Build failed: ${result || "unknown result"}.`;
  }
  status.textContent = `Last build status: ${status.textContent}`;
}

async function triggerManualJenkinsBuild(target) {
  const branch = target === "branch" ? jenkinsBuildTarget.value : "";
  const confirmation = branch
    ? `Trigger a Jenkins build for branch ${branch}?`
    : "Trigger the configured normal Jenkins build?";
  if (!window.confirm(confirmation)) return;
  jenkinsTriggerError = "";
  jenkinsTriggerErrorTarget = target;
  manualBuildTriggerPending = true;
  renderManualJenkinsStatus();
  try {
    const result = await api("/api/jenkins/builds", {
      method: "POST",
      body: JSON.stringify({ target, branch }),
    });
    state.jenkinsBuilds = [
      result.build,
      ...state.jenkinsBuilds.filter((build) => build.id !== result.build.id),
    ];
    await refreshManualJenkinsBuilds();
  } catch (error) {
    jenkinsTriggerError = error.message;
  } finally {
    manualBuildTriggerPending = false;
    renderManualJenkinsStatus();
  }
}

function renderPublishStep(run) {
  const header = element("div", "run-head");
  header.append(element("h3", "", `${text(run.issue_key)} — ${text(run.issue_summary)}`));
  header.append(element("span", `run-state ${text(run.status)}`, text(run.status).replaceAll("_", " ")));
  const meta = element(
    "p",
    "run-meta",
    `${text(run.agent)}${run.source_repo_path ? ` · repo ${text(run.source_repo_path)}` : ""} · branch ${text(run.branch)}`,
  );
  const pushed = branchPushed(run);
  const panel = element("section", "publish-step");
  const title = element("h4", "", "Next step: Push accepted branch");
  title.id = `publish-title-${run.id}`;
  panel.setAttribute("aria-labelledby", title.id);
  panel.append(title);

  const status = element("p", "subtle");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  if (run.status !== "completed") {
    status.textContent = "This run did not pass focused verification, so its changes cannot be published.";
  } else if (pushed) {
    status.textContent = "This accepted branch revision is pushed to GitHub. Jenkins can be triggered independently from Jenkins builds; creating a pull request is optional.";
  } else {
    status.textContent =
      "Review is accepted and focused verification passed. Push the reviewed branch to GitHub; this does not create a pull request.";
  }
  panel.append(status);

  const push = element("button", "primary", pushed ? "Accepted branch pushed" : "Push accepted branch to GitHub");
  push.type = "button";
  push.disabled = pushed || run.status !== "completed";
  if (run.status !== "completed") {
    push.title = "Focused verification must pass before pushing the branch.";
  }
  if (!pushed && run.status === "completed") {
    push.addEventListener("click", () => pushAcceptedBranch(run, push));
  }
  panel.append(push);

  if (pushed || run.github_pr_url) {
    const followup = element("div", "publish-followup");
    followup.append(element("h4", "", "Related actions"));
    const options = element("div", "review-options");
    const pullRequestOption = element("div", "review-option");
    pullRequestOption.append(
      element("h5", "", "GitHub pull request"),
      element("p", "", "Open or create a pull request separately from the branch push."),
    );
    if (run.github_pr_url) {
      const pullRequest = element("a", "secondary", "Open GitHub pull request");
      pullRequest.href = run.github_pr_url;
      pullRequest.target = "_blank";
      pullRequest.rel = "noopener noreferrer";
      pullRequestOption.append(pullRequest);
    } else {
      const createPr = element("button", "secondary", "Create GitHub pull request (optional)");
      createPr.type = "button";
      createPr.addEventListener("click", () => createGithubPullRequest(run, createPr));
      pullRequestOption.append(createPr);
    }
    options.append(pullRequestOption);
    if (pushed) {
      const buildOption = element("div", "review-option");
      const buildsLink = element("button", "secondary", "Open Jenkins builds");
      buildsLink.type = "button";
      buildsLink.addEventListener("click", () => showView("jenkins"));
      buildOption.append(
        element("h5", "", "Jenkins"),
        element("p", "", "Trigger and monitor builds from the Jenkins page."),
        buildsLink,
      );
      options.append(buildOption);
    }
    followup.append(options);
    panel.append(followup);
  }

  const back = element("button", "secondary", "Back to run details");
  back.type = "button";
  back.addEventListener("click", () => {
    state.runDetailModes.set(run.id, "details");
    renderRunDetail(run);
  });
  runDetail.replaceChildren(header, meta, panel, back);
  runDetail.dataset.runId = run.id;
  runDetail.dataset.updatedAt = run.updated_at || "";
}

async function updateReviewDecision(run, decision, button) {
  button.disabled = true;
  try {
    const result = await api(`/api/runs/${encodeURIComponent(run.id)}/review`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    });
    state.selectedRunId = result.run.id;
    if (decision === "accept") {
      state.runDetailModes.set(result.run.id, "publish");
    } else {
      state.runDetailModes.delete(result.run.id);
    }
    await refresh();
    setNotice(
      decision === "accept"
        ? "Review accepted. The agent result and test status are unchanged."
        : "Review reopened. You can now accept the fix or request changes.",
    );
  } catch (error) {
    setNotice(error.message);
    button.disabled = false;
  }
}

async function refreshActiveJenkinsRuns() {
  if (jenkinsStatusRefreshPending) return;
  const activeRuns = state.runs.filter(
    (run) => ["queued", "running"].includes(run.jenkins_status)
      && !(state.activeView === "runs" && state.selectedRunId === run.id),
  );
  if (activeRuns.length === 0) return;

  jenkinsStatusRefreshPending = true;
  try {
    await Promise.all(activeRuns.map(async (run) => {
      try {
        const result = await api(`/api/runs/${encodeURIComponent(run.id)}`);
        const index = state.runs.findIndex((item) => item.id === run.id);
        if (index >= 0) state.runs[index] = result.run;
      } catch (error) {
        setNotice(error.message);
      }
    }));
  } finally {
    jenkinsStatusRefreshPending = false;
  }
}

async function refresh() {
  setNotice("");
  const refreshRevision = setupRevision;
  try {
    const [health, runResult] = await Promise.all([
      api("/api/health"),
      api("/api/runs"),
    ]);
    const connection = document.querySelector("#connection");
    connection.textContent = health.jiraConfigured ? "Jira connected" : "Jira needs configuration";
    connection.classList.toggle("ok", health.jiraConfigured);
    connection.classList.toggle("error", !health.jiraConfigured);
    const branchBuildsWereConfigured = state.jenkinsBranchBuildsConfigured;
    state.jenkinsPipelineBuildsConfigured = Boolean(health.jenkinsPipelineBuildsConfigured);
    state.jenkinsBranchBuildsConfigured = Boolean(health.jenkinsBranchBuildsConfigured);
    if (branchBuildsWereConfigured !== state.jenkinsBranchBuildsConfigured) {
      jenkinsBranchesLoaded = false;
    }
    state.repoConfigured = Boolean(health.repoConfigured);
    if (refreshRevision === setupRevision) {
      state.verifiedSetup = {
        repository: Boolean(health.verifiedSetup.repository),
        jira: Boolean(health.verifiedSetup.jira),
        jenkins: Boolean(health.verifiedSetup.jenkins),
      };
      state.setupLoaded = true;
      renderSetup();
    }
    if (!jiraSettingsLoaded && !jiraUrlForm.contains(document.activeElement)) {
      jiraUrlInput.value = text(health.jiraBaseUrl);
      jiraProjectKeyInput.value = text(health.jiraProjectKey);
      jiraEmailInput.value = text(health.jiraEmail);
      jiraSettingsLoaded = true;
    }
    if (
      !jenkinsSettingsLoaded && !jenkinsForm.contains(document.activeElement)
    ) {
      jenkinsUrlInput.value = text(health.jenkinsUrl);
      jenkinsPipelineJobPathInput.value = text(health.jenkinsPipelineJobPath);
      jenkinsJobPathInput.value = text(health.jenkinsJobPath);
      jenkinsUsernameInput.value = text(health.jenkinsUsername);
      jenkinsSettingsLoaded = true;
      if (health.jenkinsConnectionConfigured && !health.jenkinsConfigured) {
        jenkinsStatus.textContent =
          "Add and verify a normal job path to complete setup.";
      }
    }
    if (!repoSettingsLoaded && document.activeElement !== repoPathInput) {
      repoPathInput.value = text(health.sourceRepoPath);
      repoSettingsLoaded = true;
      if (state.repoConfigured) {
        repoStatus.textContent = "A local repository is configured for new runs.";
        repoStatus.classList.add("success");
      } else if (health.sourceRepoPath) {
        repoStatus.textContent = "The saved path is unavailable. Verify another Git checkout.";
        repoStatus.classList.add("error");
      }
    }
    state.runs = runResult.runs;
    await refreshActiveJenkinsRuns();
    const latestRuns = new Map();
    for (const run of state.runs) {
      if (!latestRuns.has(run.issue_key)) latestRuns.set(run.issue_key, run);
    }
    state.issues = state.issues.map((issue) => ({
      ...issue,
      run: latestRuns.get(issue.key),
    }));
    renderIssues();
    renderRuns();
    if (state.activeView === "jenkins") await loadJenkinsPage();
  } catch (error) {
    const connection = document.querySelector("#connection");
    connection.textContent = "Connection error";
    connection.classList.add("error");
    setNotice(error.message);
    if (state.issues.length === 0) {
      issueRows.replaceChildren();
      const row = element("tr");
      const cell = element("td", "empty", error.message);
      cell.colSpan = 6;
      row.append(cell);
      issueRows.append(row);
    }
    await loadRunsOnly();
  }
}

async function saveJiraBaseUrl(event) {
  event.preventDefault();
  state.savingSetup = true;
  renderSetup();
  jiraUrlSubmit.disabled = true;
  jiraUrlStatus.classList.remove("success", "error");
  jiraUrlStatus.textContent = "Verifying and saving Jira site…";
  try {
    const result = await api("/api/config/jira", {
      method: "POST",
      body: JSON.stringify({
        baseUrl: jiraUrlInput.value.trim(),
        projectKey: jiraProjectKeyInput.value.trim(),
        email: jiraEmailInput.value.trim(),
        apiToken: jiraTokenInput.value,
      }),
    });
    jiraUrlInput.value = result.jiraBaseUrl;
    jiraProjectKeyInput.value = result.jiraProjectKey;
    jiraEmailInput.value = result.jiraEmail;
    jiraTokenInput.value = "";
    jiraUrlSaved = true;
    jiraUrlSubmit.textContent = "Saved";
    setupRevision += 1;
    state.verifiedSetup.jira = true;
    state.setupDirty.jira = false;
    resetIssueSearch();
    renderSetup();
    jiraUrlStatus.textContent = "Jira site verified. API token stored in the OS keyring.";
    jiraUrlStatus.classList.add("success");
    const connection = document.querySelector("#connection");
    connection.textContent = "Jira connected";
    connection.classList.add("ok");
    connection.classList.remove("error");
  } catch (error) {
    jiraUrlStatus.textContent = error.message;
    jiraUrlStatus.classList.add("error");
  } finally {
    jiraUrlSubmit.disabled = jiraUrlSaved;
    state.savingSetup = false;
    renderSetup();
  }
}

async function saveJenkinsConfiguration(event) {
  event.preventDefault();
  state.savingSetup = true;
  renderSetup();
  jenkinsSubmit.disabled = true;
  jenkinsStatus.classList.remove("success", "error");
  jenkinsStatus.textContent = "Verifying Jenkins connection and job paths…";
  try {
    const result = await api("/api/config/jenkins", {
      method: "POST",
      body: JSON.stringify({
        url: jenkinsUrlInput.value.trim(),
        pipelineJobPath: jenkinsPipelineJobPathInput.value.trim(),
        jobPath: jenkinsJobPathInput.value.trim(),
        username: jenkinsUsernameInput.value.trim(),
        apiToken: jenkinsTokenInput.value,
        buildToken: jenkinsBuildTokenInput.value,
      }),
    });
    if (jenkinsBuildTokenInput.value && !result.jenkinsBuildTokenConfigured) {
      throw new Error("The Jenkins build token was not saved. Restart LoopRunner and try again.");
    }
    jenkinsUrlInput.value = result.jenkinsUrl;
    jenkinsPipelineJobPathInput.value = result.jenkinsPipelineJobPath;
    jenkinsJobPathInput.value = result.jenkinsJobPath;
    jenkinsUsernameInput.value = result.jenkinsUsername;
    jenkinsTokenInput.value = "";
    jenkinsBuildTokenInput.value = "";
    jenkinsSettingsLoaded = true;
    state.jenkinsPipelineBuildsConfigured = Boolean(result.jenkinsPipelineBuildsConfigured);
    state.jenkinsBranchBuildsConfigured = Boolean(result.jenkinsBranchBuildsConfigured);
    setupRevision += 1;
    state.verifiedSetup.jenkins = Boolean(result.jenkinsPipelineBuildsConfigured);
    state.setupDirty.jenkins = false;
    resetIssueSearch();
    renderSetup();
    jenkinsBranchesLoaded = false;
    jenkinsSubmit.textContent = "Saved";
    jenkinsStatus.textContent = result.jenkinsConfigured
      ? "Jenkins job paths verified. Settings saved locally; API token stored in the OS keyring."
      : "Jenkins account verified and saved. Add a job path later to enable builds.";
    jenkinsStatus.classList.add("success");
    if (state.activeView === "jenkins") await loadJenkinsPage();
  } catch (error) {
    jenkinsStatus.textContent = error.message;
    jenkinsStatus.classList.add("error");
  } finally {
    jenkinsSubmit.disabled = false;
    state.savingSetup = false;
    renderSetup();
  }
}

async function saveSourceRepoPath(event) {
  event.preventDefault();
  state.savingSetup = true;
  renderSetup();
  repoSubmit.disabled = true;
  repoStatus.classList.remove("success", "error");
  repoStatus.textContent = "Verifying the local Git repository…";
  try {
    const result = await api("/api/config/repository", {
      method: "POST",
      body: JSON.stringify({ path: repoPathInput.value.trim() }),
    });
    repoPathInput.value = result.sourceRepoPath;
    repoSubmit.textContent = "Saved";
    repoStatus.textContent =
      "Repository verified and saved. Existing runs remain bound to their original repository.";
    repoStatus.classList.add("success");
    state.repoConfigured = true;
    setupRevision += 1;
    state.verifiedSetup.repository = true;
    state.setupDirty.repository = false;
    resetIssueSearch();
    renderSetup();
  } catch (error) {
    repoStatus.textContent = error.message;
    repoStatus.classList.add("error");
  } finally {
    repoSubmit.disabled = false;
    state.savingSetup = false;
    renderSetup();
  }
}

async function executeJql(event) {
  event.preventDefault();
  const jql = jqlInput.value.trim();
  const queryVersion = ++issueQueryVersion;
  jqlSubmit.disabled = true;
  jqlStatus.textContent = "Executing JQL query…";
  try {
    const result = await api("/api/issues/search", {
      method: "POST",
      body: JSON.stringify({ jql }),
    });
    if (queryVersion !== issueQueryVersion) return;
    state.jql = result.jql;
    state.issues = result.issues;
    state.issueSearchSucceeded = true;
    renderSetup();
    jqlInput.value = result.jql;
    renderIssues();
    jqlStatus.textContent = `${result.issues.length} issue${result.issues.length === 1 ? "" : "s"} found.`;
    await loadRunsOnly();
  } catch (error) {
    if (queryVersion === issueQueryVersion) jqlStatus.textContent = error.message;
  } finally {
    if (queryVersion === issueQueryVersion) {
      jqlSubmit.disabled = false;
    }
  }
}

async function loadRunsOnly() {
  try {
    const result = await api("/api/runs");
    state.runs = result.runs;
    await refreshActiveJenkinsRuns();
    renderRuns();
    if (state.activeView === "jenkins") await loadJenkinsPage();
  } catch (error) {
    setNotice(error.message);
  }
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => showView(tab.dataset.view));
});
repoForm.addEventListener("submit", saveSourceRepoPath);
repoPathInput.addEventListener("input", () => {
  repoSettingsLoaded = true;
  state.setupDirty.repository = true;
  renderSetup();
  repoSubmit.textContent = "Verify & Save";
  repoStatus.textContent = "";
  repoStatus.classList.remove("success", "error");
});
jiraUrlForm.addEventListener("submit", saveJiraBaseUrl);
jiraUrlForm.addEventListener("input", () => {
  jiraSettingsLoaded = true;
  state.setupDirty.jira = true;
  renderSetup();
  jiraUrlSaved = false;
  jiraUrlSubmit.disabled = false;
  jiraUrlSubmit.textContent = "Verify & Save";
  jiraUrlStatus.textContent = "";
  jiraUrlStatus.classList.remove("success", "error");
});
jenkinsForm.addEventListener("submit", saveJenkinsConfiguration);
jenkinsForm.addEventListener("input", () => {
  jenkinsSettingsLoaded = true;
  state.setupDirty.jenkins = true;
  renderSetup();
  jenkinsSubmit.textContent = "Verify & Save";
  jenkinsStatus.textContent = "";
  jenkinsStatus.classList.remove("success", "error");
});
jenkinsBuildTarget.addEventListener("change", () => {
  jenkinsTriggerError = "";
  renderManualJenkinsStatus();
});
jenkinsBuildTrigger.addEventListener("click", () => triggerManualJenkinsBuild("branch"));
jenkinsNormalTrigger.addEventListener("click", () => triggerManualJenkinsBuild("pipeline"));
jqlForm.addEventListener("submit", executeJql);
editConfiguration.addEventListener("click", () => {
  state.editingSetup = true;
  renderSetup();
});
finishConfiguration.addEventListener("click", () => {
  state.editingSetup = false;
  renderSetup();
});
resetConfiguration.addEventListener("click", async () => {
  if (!window.confirm(
    "Reset this account's repository, Jira and Jenkins configuration and remove its saved tokens? "
    + "Your account, run history and branches will be kept."
  )) return;
  state.savingSetup = true;
  setupRevision += 1;
  resetConfigurationStatus.classList.remove("success", "error");
  resetConfigurationStatus.textContent = "Resetting configuration…";
  renderSetup();
  try {
    await api("/api/config/reset", { method: "POST" });
    window.location.reload();
  } catch (error) {
    resetConfigurationStatus.textContent = error.message;
    resetConfigurationStatus.classList.add("error");
  } finally {
    state.savingSetup = false;
    renderSetup();
  }
});
renderIssues();

void initializeSession();
