/**
 * @file      jenkins.js
 * @brief     Controls Jenkins builds in the LoopRunner dashboard.
 * @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
 * @date      2026-12-23
 * @version   1.0.0
 *
 * @details   Loads Jenkins branches and build status and handles build actions.
 *
 * @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
 * @license   GPL3
 */

export function createJenkinsController({
  state, api, element, text,
  jenkinsBuildTarget, jenkinsBuildTrigger, jenkinsBuildStatus,
  jenkinsNormalTrigger, jenkinsNormalStatus,
}) {
  let manualBuildsRefreshPending = false;
  let manualBuildTriggerPending = false;
  let jenkinsBranchesLoaded = false;
  let jenkinsBranchesError = "";
  let jenkinsPageError = "";
  let jenkinsTriggerError = "";
  let jenkinsTriggerErrorTarget = "";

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

  return {
    loadJenkinsPage,
    renderManualJenkinsStatus,
    triggerManualJenkinsBuild,
    invalidateJenkinsBranches: () => { jenkinsBranchesLoaded = false; },
    clearJenkinsTriggerError: () => { jenkinsTriggerError = ""; },
  };
}
