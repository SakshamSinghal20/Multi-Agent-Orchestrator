const $ = (selector) => document.querySelector(selector);
const state = { selectedId: null, current: null, lastSignature: "", lastAnnouncedStatus: "", lastPlanPhase: "", creating: false, busy: false, toastTimer: null };

const STATUS = {
  CREATED: "Created", PLANNING: "Planning", PLAN_READY: "Plan ready",
  EXECUTING: "Executing", AWAITING_APPROVAL: "Needs approval",
  COMPLETED: "Completed", REJECTED: "Rejected",
  PLANNING_FAILED: "Planning failed", EXECUTION_FAILED: "Execution failed",
  DELIVERY_UNCERTAIN: "Delivery uncertain",
};

const EVENT = {
  RUN_CREATED: "Run created", PLANNING_STARTED: "Planner started",
  PLAN_READY: "Plan saved", PLAN_CONFIRMED: "Plan confirmed",
  STEP_STARTED: "Step dispatched", STEP_COMPLETED: "Step completed",
  APPROVAL_REQUESTED: "Approval requested", ACTION_APPROVED: "Action approved",
  ACTION_REJECTED: "Action rejected", DELIVERY_STARTED: "Delivery started",
  DELIVERY_COMPLETED: "Provider accepted delivery", RUN_COMPLETED: "Run completed",
  STEP_FAILED: "Step failed", RUN_FAILED: "Run failed",
  DELIVERY_UNCERTAIN: "Delivery outcome uncertain",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

function shortId(id) { return id ? id.slice(0, 8) : ""; }
function readableTime(value) { return new Date(value).toLocaleString(undefined, { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" }); }

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => { element.hidden = true; }, 3500);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map((item) => item.msg).join(" ")
      : (data.detail || "The request failed. Try again.");
    throw new Error(detail);
  }
  return data;
}

function showCreateView() {
  state.creating = true;
  $("#create-view").hidden = false;
  $("#workspace").hidden = true;
  $("#new-run-trigger").hidden = true;
  $("#goal").focus();
}

function showRunView() {
  state.creating = false;
  $("#create-view").hidden = true;
  $("#workspace").hidden = false;
  $("#new-run-trigger").hidden = false;
}

function selectRun(id) {
  state.selectedId = id;
  state.lastSignature = "";
  state.lastAnnouncedStatus = "";
  state.lastPlanPhase = "";
  window.location.hash = id ? `run=${id}` : "";
  showRunView();
  $("#run-picker").value = id;
  loadSelected();
  loadRecent();
  if (window.innerWidth < 700) $("#workspace").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function loadRecent() {
  try {
    const runs = await api("/api/v1/runs");
    const picker = $("#run-picker");
    $("#run-picker-wrap").hidden = !runs.length;
    picker.innerHTML = runs.map((run) => `<option value="${escapeHtml(run.id)}">${escapeHtml((run.goal.length > 34 ? `${run.goal.slice(0, 34)}…` : run.goal))} · ${escapeHtml(STATUS[run.status] || run.status)}</option>`).join("");
    if (state.selectedId && runs.some((run) => run.id === state.selectedId)) picker.value = state.selectedId;
    return runs;
  } catch (error) {
    toast(error.message);
    return [];
  }
}

function renderProgress(run) {
  const labels = ["Plan", "Work", "Send"];
  let active = 0;
  if (run.status === "EXECUTING") active = run.approval?.status === "APPROVED" ? 2 : 1;
  if (run.status === "AWAITING_APPROVAL" || run.status === "REJECTED" || run.status === "DELIVERY_UNCERTAIN") active = 2;
  if (run.status === "COMPLETED") active = 2;
  const complete = run.status === "COMPLETED";
  $("#progress").innerHTML = labels.map((label, index) => `<li class="${index < active || (complete && index === active) ? "done" : index === active ? "active" : ""}" ${index === active && !complete ? 'aria-current="step"' : ""}><span class="number">${index + 1}</span>${label}</li>`).join("");
  $("#mobile-progress-label").textContent = complete ? "All steps complete" : `${labels[active]} · ${STATUS[run.status] || run.status}`;
}

function renderPlan(run) {
  const content = $("#plan-content");
  if (!run.plan) {
    $("#plan-caption").textContent = "Being prepared";
    content.innerHTML = '<div class="plan-placeholder" aria-label="Planner is preparing a plan"><span class="skeleton"></span><span class="skeleton"></span><span class="skeleton"></span></div>';
    return;
  }
  $("#plan-caption").textContent = `${run.plan.length} steps`;
  content.innerHTML = `<ol class="plan-list">${run.plan.map((item, index) => {
    const step = run.steps[index];
    const status = step?.status || "PENDING";
    const css = status === "COMPLETED" ? "complete" : status === "RUNNING" ? "active" : "";
    const detail = item.tool === "pricing.research" ? "Read three pricing sources" : item.tool === "report.create" ? "Write the comparison" : "Wait for your approval before sending";
    const stateLabel = status === "COMPLETED" ? "Done" : status === "RUNNING" ? "In progress" : "Waiting";
    return `<li class="plan-item ${css}"><span class="plan-index">${index + 1}</span><div><h4>${escapeHtml(item.name)}</h4><p>${detail}</p></div><span class="plan-state">${stateLabel}</span></li>`;
  }).join("")}</ol>`;
}

function renderReport(run) {
  const section = $("#report-details");
  section.hidden = !run.report || run.status === "AWAITING_APPROVAL";
  if (run.report) {
    $("#report-content").textContent = run.report;
    $("#report-download").href = `/api/v1/runs/${encodeURIComponent(run.id)}/report`;
  }
}

function renderAction(run) {
  const panel = $("#action-panel");
  panel.hidden = false;
  panel.className = "action-panel";
  if (run.status === "PLAN_READY") {
    panel.innerHTML = '<h3>Review the plan</h3><p>Check the three steps below. You will review the message separately before it is sent.</p><div class="action-buttons"><button type="button" class="button primary" id="confirm-plan">Confirm plan</button></div>';
    $("#confirm-plan").addEventListener("click", async () => {
      await perform(() => api(`/api/v1/runs/${run.id}/confirm`, { method: "POST", body: JSON.stringify({ state_version: run.state_version }) }), "Plan confirmed");
    });
  } else if (run.status === "AWAITING_APPROVAL" && run.approval) {
    panel.classList.add("approval");
    const action = run.approval.payload;
    panel.innerHTML = `<h3>Review the message</h3><p>Check the recipient and full message before approving. This request expires ${escapeHtml(readableTime(run.approval.expires_at))}.</p><div class="email-review"><div class="email-row"><strong>To</strong><span>${escapeHtml(action.recipient)}</span></div><div class="email-row"><strong>Subject</strong><span>${escapeHtml(action.subject)}</span></div><h4>Message</h4><div class="message-body" role="region" aria-label="Full message" tabindex="0">${escapeHtml(action.body)}</div><details class="technical-details"><summary>Technical details</summary><p>Report SHA-256: ${escapeHtml(action.report_sha256)}</p></details></div><div class="action-buttons"><button type="button" class="button primary" id="approve-send">Approve and send</button><button type="button" class="button danger" id="reject-send">Reject</button></div><div id="reject-box" class="reject-reason" hidden><label class="sr-only" for="reject-reason">Reason for rejection</label><input id="reject-reason" placeholder="Reason for rejection (optional)" /><button type="button" class="button secondary" id="confirm-rejection">Confirm rejection</button></div><p class="action-footnote">${run.delivery_mode === "demo" ? "Demo mode stores this message locally. No email leaves the app." : "SMTP mode sends this email to the approved recipient."}</p>`;
    $("#approve-send").addEventListener("click", async () => {
      await perform(() => api(`/api/v1/approvals/${run.approval.id}/decision`, { method: "POST", body: JSON.stringify({ decision: "APPROVE", state_version: run.state_version }) }), "Action approved");
    });
    $("#reject-send").addEventListener("click", () => { $("#reject-box").hidden = false; $("#reject-reason").focus(); });
    $("#confirm-rejection").addEventListener("click", async () => {
      const reason = $("#reject-reason").value;
      await perform(() => api(`/api/v1/approvals/${run.approval.id}/decision`, { method: "POST", body: JSON.stringify({ decision: "REJECT", state_version: run.state_version, reason }) }), "Action rejected");
    });
  } else if (run.status === "COMPLETED") {
    panel.innerHTML = `<h3>Run complete</h3><p>${run.delivery?.mode === "demo" ? "The approved message is in the demo outbox. No email was sent." : "The provider accepted the approved email."} Receipt: <strong>${escapeHtml(run.delivery?.receipt || "Recorded")}</strong></p>`;
  } else if (["REJECTED", "PLANNING_FAILED", "EXECUTION_FAILED", "DELIVERY_UNCERTAIN"].includes(run.status)) {
    panel.classList.add("failure");
    panel.innerHTML = `<h3>${escapeHtml(STATUS[run.status])}</h3><p>${escapeHtml(run.error || (run.status === "REJECTED" ? "You rejected the message. No delivery was attempted." : "Open activity history for details."))}</p>`;
  } else if (run.status === "EXECUTING") {
    const sending = run.approval?.status === "APPROVED";
    panel.innerHTML = `<h3>${sending ? "Sending the approved message" : "Preparing the report"}</h3><p>${sending ? "Waiting for the provider result. The message will not be sent a second time automatically." : "The worker is running the confirmed plan. This page updates automatically."}</p>`;
  } else {
    panel.innerHTML = '<h3>Preparing the plan</h3><p>The worker is setting up the three steps for your review.</p>';
  }
}

function renderActivity(run) {
  $("#event-count").textContent = `${run.events.length} events`;
  $("#activity-list").innerHTML = [...run.events].reverse().map((event) => {
    const detail = event.payload?.tool || event.payload?.reason || event.payload?.receipt || "";
    return `<li><strong>${escapeHtml(EVENT[event.type] || event.type)}</strong><small>${escapeHtml(readableTime(event.created_at))} · ${escapeHtml(event.actor)}</small>${detail ? `<p>${escapeHtml(detail)}</p>` : ""}</li>`;
  }).join("");
}

function renderRun(run) {
  if (!state.creating) showRunView();
  $("#run-id").textContent = shortId(run.id);
  $("#run-goal").textContent = run.goal;
  $("#run-description").textContent = `Created ${readableTime(run.created_at)} · ${run.recipient}`;
  const badge = $("#run-status");
  badge.textContent = STATUS[run.status] || run.status;
  const announcement = `${run.id}:${run.status}`;
  if (!state.creating && state.lastAnnouncedStatus !== announcement) {
    $("#live-status").textContent = `Run ${shortId(run.id)}: ${badge.textContent}`;
    state.lastAnnouncedStatus = announcement;
  }
  badge.className = `state-badge ${run.status === "PLAN_READY" ? "ready" : run.status === "EXECUTING" ? "executing" : run.status === "AWAITING_APPROVAL" ? "approval" : run.status === "COMPLETED" ? "completed" : ["REJECTED", "PLANNING_FAILED", "EXECUTION_FAILED", "DELIVERY_UNCERTAIN"].includes(run.status) ? "failed" : ""}`;
  $("#environment-label").textContent = run.delivery_mode === "demo" ? "Demo mode" : "SMTP mode";
  renderProgress(run);
  renderAction(run);
  renderPlan(run);
  renderReport(run);
  renderActivity(run);
  if (state.lastPlanPhase !== run.status) {
    $("#plan-details").open = run.status === "PLAN_READY";
    $("#activity-details").open = ["PLANNING_FAILED", "EXECUTION_FAILED", "DELIVERY_UNCERTAIN"].includes(run.status);
    state.lastPlanPhase = run.status;
  }
}

async function loadSelected() {
  if (!state.selectedId || state.busy) return;
  try {
    const run = await api(`/api/v1/runs/${encodeURIComponent(state.selectedId)}`);
    if (run.id !== state.selectedId) return;
    const signature = JSON.stringify(run);
    if (signature === state.lastSignature) return;
    state.current = run;
    state.lastSignature = signature;
    renderRun(run);
    loadRecent();
  } catch (error) {
    toast(error.message);
  }
}

async function perform(action, success) {
  if (state.busy) return;
  state.busy = true;
  try {
    const run = await action();
    state.current = run;
    state.lastSignature = JSON.stringify(run);
    renderRun(run);
    loadRecent();
    toast(success);
  } catch (error) {
    toast(error.message);
    state.lastSignature = "";
  } finally {
    state.busy = false;
    if (!state.lastSignature) await loadSelected();
  }
}

$("#run-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("#form-error");
  error.hidden = true;
  const goal = $("#goal").value.trim();
  const recipient = $("#recipient").value.trim();
  const source_urls = [1, 2, 3].map((number) => $(`#source-${number}`).value.trim()).filter(Boolean);
  if (goal.length < 10 || !$("#recipient").validity.valid || (source_urls.length !== 0 && source_urls.length !== 3)) {
    error.textContent = source_urls.length > 0 && source_urls.length !== 3 ? "Enter all three source URLs or leave them blank." : "Enter a goal and a valid report recipient.";
    error.hidden = false;
    return;
  }
  const button = $("#create-button");
  button.disabled = true;
  button.querySelector("span").textContent = "Creating run…";
  try {
    const run = await api("/api/v1/runs", { method: "POST", body: JSON.stringify({ goal, recipient, source_urls }) });
    selectRun(run.id);
    toast("Run created. The planner is preparing the plan.");
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Create run";
  }
});

$("#copy-id").addEventListener("click", async () => {
  if (!state.current) return;
  try { await navigator.clipboard.writeText(state.current.id); toast("Run ID copied"); }
  catch { toast("Could not copy the run ID"); }
});

$("#new-run-trigger").addEventListener("click", showCreateView);
$("#run-picker").addEventListener("change", (event) => selectRun(event.target.value));

async function boot() {
  const runs = await loadRecent();
  const match = window.location.hash.match(/^#run=([0-9a-f-]{36})$/i);
  if (match && runs.some((run) => run.id === match[1])) state.selectedId = match[1];
  else if (runs.length) state.selectedId = runs[0].id;
  if (state.selectedId) {
    $("#run-picker").value = state.selectedId;
    await loadSelected();
  } else showCreateView();
  if (match && window.innerWidth < 700) $("#workspace").scrollIntoView({ behavior: "auto", block: "start" });
  setInterval(loadSelected, 1400);
  setInterval(loadRecent, 5000);
}

boot();
