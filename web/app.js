"use strict";

const state = { issues: [], runs: [], selectedRunId: null, activeView: "issues" };
const issueRows = document.querySelector("#issue-rows");
const notice = document.querySelector("#notice");
const runTabs = document.querySelector("#run-tabs");
const runDetail = document.querySelector("#run-detail");
let runDetailRequest = 0;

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
    const cell = element("td", "empty", "No Jira issues found for this project.");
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
    const assign = element("button", "assign", "Assign");
    assign.type = "button";
    assign.disabled = Boolean(issue.run && ["awaiting_approval", "running"].includes(issue.run.status));
    assign.addEventListener("click", async () => {
      assign.disabled = true;
      try {
        const result = await api("/api/runs", {
          method: "POST",
          body: JSON.stringify({ issueKey: issue.key, summary: issue.summary, agent: select.value }),
        });
        state.selectedRunId = result.run.id;
        setNotice(`${issue.key} assigned. Review the run, then approve it before the agent starts.`);
        await refresh();
        showView("runs");
      } catch (error) {
        setNotice(error.message);
        assign.disabled = false;
      }
    });
    controls.append(select, assign);
    actionCell.append(controls);
    row.append(keyCell, summaryCell, statusCell, assigneeCell, runCell, actionCell);
    issueRows.append(row);
  }
}

function renderRuns() {
  document.querySelector("#run-count").textContent = String(state.runs.length);
  runTabs.replaceChildren();
  if (state.runs.length === 0) {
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
  renderRunDetail(selected);
  if (selected) loadRunDetail(selected.id);
}

async function loadRunDetail(runId) {
  const request = ++runDetailRequest;
  try {
    const result = await api(`/api/runs/${encodeURIComponent(runId)}`);
    if (request === runDetailRequest && state.selectedRunId === runId) {
      renderRunDetail(result.run);
    }
  } catch (error) {
    if (request === runDetailRequest && state.selectedRunId === runId) {
      runDetail.replaceChildren(element("p", "notice", error.message));
    }
  }
}

function renderRunDetail(run) {
  runDetail.replaceChildren();
  if (!run) return;
  const header = element("div", "run-head");
  header.append(element("h3", "", `${text(run.issue_key)} — ${text(run.issue_summary)}`));
  header.append(element("span", `run-state ${text(run.status)}`, text(run.status).replaceAll("_", " ")));
  if (run.status === "awaiting_approval") {
    const approve = element("button", "approve", "Approve & start");
    approve.type = "button";
    approve.addEventListener("click", async () => {
      if (!window.confirm(`Start GitHub Copilot CLI for ${run.issue_key}? It will edit a separate worktree.`)) return;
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
  const output = element("pre", "log-output", text(run.log) || "Waiting for output…");
  output.setAttribute("aria-label", `Log output for ${text(run.issue_key)}`);
  runDetail.append(header, meta, output);
  output.scrollTop = output.scrollHeight;
}

async function refresh() {
  setNotice("");
  try {
    const [health, issueResult, runResult] = await Promise.all([
      api("/api/health"),
      api("/api/issues"),
      api("/api/runs"),
    ]);
    const connection = document.querySelector("#connection");
    connection.textContent = health.jiraConfigured ? "Jira connected" : "Jira needs configuration";
    connection.classList.toggle("ok", health.jiraConfigured);
    connection.classList.toggle("error", !health.jiraConfigured);
    state.issues = issueResult.issues;
    state.runs = runResult.runs;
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
document.querySelector("#refresh").addEventListener("click", refresh);

refresh();
window.setInterval(refresh, 3000);
