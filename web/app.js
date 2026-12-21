"use strict";

const JIRA_ARTIFACT_FORMAT_VERSION = 2;
const state = {
  issues: [],
  runs: [],
  selectedRunId: null,
  activeView: "issues",
  jql: null,
  attachmentChoices: new Map(),
};
const issueRows = document.querySelector("#issue-rows");
const notice = document.querySelector("#notice");
const jiraUrlForm = document.querySelector("#jira-url-form");
const jiraUrlInput = document.querySelector("#jira-base-url");
const jiraUrlSubmit = document.querySelector("#jira-url-submit");
const jiraUrlStatus = document.querySelector("#jira-url-status");
const jqlForm = document.querySelector("#jql-form");
const jqlInput = document.querySelector("#jql-query");
const jqlSubmit = document.querySelector("#jql-submit");
const jqlStatus = document.querySelector("#jql-status");
const runTabs = document.querySelector("#run-tabs");
const runDetail = document.querySelector("#run-detail");
let runDetailRequest = 0;
let pendingRunDetail = null;
let issueQueryVersion = 0;
let jiraUrlSaved = false;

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
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
  return body;
}

function showView(name) {
  state.activeView = name;
  document.querySelectorAll(".tab").forEach((tab) => {
    const active = tab.dataset.view === name;
    tab.classList.toggle("active", active);
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
  document.querySelector("#issues-view").hidden = name !== "issues";
  document.querySelector("#runs-view").hidden = name !== "runs";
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
    loadRunDetail(selected.id, selected.updated_at);
  } else if (runDetail.dataset.updatedAt !== selected.updated_at) {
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
    `${text(run.agent)} · branch ${text(run.branch)}${run.worktree ? ` · ${text(run.worktree)}` : ""}`,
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
    const decisionStatus = element("p", "review-status");
    decisionStatus.setAttribute("role", "status");
    decisionStatus.setAttribute("aria-live", "polite");

    if (run.review_status === "accepted") {
      decisionStatus.textContent = "Fix accepted. Agent and test results remain unchanged.";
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
      reviewActions.append(decisionStatus, upload, reopen);
    } else {
      decisionStatus.textContent =
        "Choose whether to accept this fix or request a revision. Accepting enables artifact upload to Jira.";
      const controls = element("div", "review-controls");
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

      controls.append(accept, requestChanges, upload);
      reviewActions.append(decisionStatus, controls, form);
    }
    review.append(reviewActions);
  }
  const output = element("pre", "log-output", text(run.log) || "Waiting for output…");
  output.setAttribute("aria-label", `Log output for ${text(run.issue_key)}`);
  output.dataset.runId = run.id;
  runDetail.append(header, meta, review, output);
  runDetail.dataset.runId = run.id;
  runDetail.dataset.updatedAt = run.updated_at || "";
  output.scrollTop = followLog
    ? output.scrollHeight
    : Math.min(previousScrollTop, output.scrollHeight - output.clientHeight);
}

async function updateReviewDecision(run, decision, button) {
  button.disabled = true;
  try {
    const result = await api(`/api/runs/${encodeURIComponent(run.id)}/review`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    });
    state.selectedRunId = result.run.id;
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

async function refresh() {
  setNotice("");
  try {
    const [health, runResult] = await Promise.all([
      api("/api/health"),
      api("/api/runs"),
    ]);
    const connection = document.querySelector("#connection");
    connection.textContent = health.jiraConfigured ? "Jira connected" : "Jira needs configuration";
    connection.classList.toggle("ok", health.jiraConfigured);
    connection.classList.toggle("error", !health.jiraConfigured);
    if (document.activeElement !== jiraUrlInput) {
      jiraUrlInput.value = health.jiraBaseUrl;
    }
    state.runs = runResult.runs;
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
  jiraUrlSubmit.disabled = true;
  jiraUrlStatus.textContent = "Verifying and saving Jira site…";
  try {
    const result = await api("/api/config/jira", {
      method: "POST",
      body: JSON.stringify({ baseUrl: jiraUrlInput.value.trim() }),
    });
    jiraUrlInput.value = result.jiraBaseUrl;
    jiraUrlSaved = true;
    jiraUrlSubmit.textContent = "Saved";
    state.jql = null;
    state.issues = [];
    state.attachmentChoices.clear();
    issueQueryVersion += 1;
    jqlSubmit.disabled = false;
    renderIssues();
    jqlStatus.textContent = "Jira site updated. Execute a JQL query to load issues.";
    jiraUrlStatus.textContent = "Jira site connected and saved locally.";
    const connection = document.querySelector("#connection");
    connection.textContent = "Jira connected";
    connection.classList.add("ok");
    connection.classList.remove("error");
  } catch (error) {
    jiraUrlStatus.textContent = error.message;
  } finally {
    jiraUrlSubmit.disabled = jiraUrlSaved;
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
    renderRuns();
  } catch (error) {
    setNotice(error.message);
  }
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => showView(tab.dataset.view));
});
jiraUrlForm.addEventListener("submit", saveJiraBaseUrl);
jqlForm.addEventListener("submit", executeJql);
renderIssues();

refresh();
window.setInterval(refresh, 3000);
