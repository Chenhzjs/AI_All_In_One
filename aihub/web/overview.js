"use strict";
/* Task overview (side panel): what a task is for and where it stands, without opening its chat.
 * One click on a task card opens it, a double click (or "Open") goes to the task page #t/<id>.
 *
 *   goal      the description (first part; "More" shows all)
 *   status    the task's "## Status": 2-4 sentences its agents keep current through update_task(summary)
 *             (every message AIHub sends them asks for it); "Ask for an update" asks an idle agent now
 *   progress  acceptance criteria and checklist
 *   agents    the task's members and what each is doing (from /api/tasks/<id>/chats)
 *   activity  the latest lines of the task's Activity
 * Uses app.js helpers (api, post, esc, ic, md, ago, avatar, agentInfo, showPanel, closePanel, STATUS). */

const OV = { id: "", members: null, more: false };

function openOverview(id) {
  if (OV.id !== id) { OV.members = null; OV.more = false; }
  OV.id = id;
  state.panel = "overview";
  state.taskId = id;
  renderOverview();
  $$(".tcard").forEach((c) => c.classList.toggle("on", c.dataset.task === id));
  api(`/api/tasks/${encodeURIComponent(id)}/chats`).then((data) => {
    if (OV.id !== id || state.panel !== "overview") return;
    OV.members = data.participants || [];
    renderOverview();
  }).catch(() => { if (OV.id === id) { OV.members = []; renderOverview(); } });
}

const ovTime = (stamp) => stamp ? Date.parse(String(stamp).replace(" ", "T")) || 0 : 0;

function ovStatus(t) {
  const latest = Math.max(0, ...t.activity.map((a) => ovTime(a.ts)), ovTime(t.updated) - 60000);
  const at = ovTime(t.summary_at);
  const stale = t.summary && latest > at + 60000;  // something happened after the Status was written
  const who = [t.summary_by, t.summary_at && ago(at / 1000, " ago")].filter(Boolean).join(" · ");
  const ask = OV.members && !OV.members.length ? ""  // nobody to ask
    : `<button type="button" class="btn ghost xs" data-ov-ask title="Ask an idle agent on this task to write the status now">${ic("sparkle")}Ask for an update</button>`;
  if (!t.summary) {
    return `<div class="ov-status empty"><p class="muted small">No status yet. ${OV.members && !OV.members.length
      ? "Add an agent on the task page; it writes the status as it works." : "The task's agents write it after their next turn."}</p>
      ${t.status !== "done" ? ask : ""}</div>`;
  }
  return `<div class="ov-status${stale ? " stale" : ""}"><div class="md">${md(t.summary, taskFileDir(t))}</div>
    <div class="ov-meta small muted">${esc(who)}${stale ? ` · <span class="warn-t">older than the latest activity</span>` : ""}
      ${t.status !== "done" ? `<span class="grow"></span>${ask}` : ""}</div></div>`;
}

function ovGoal(t) {
  const text = (t.description || "").trim();
  if (!text) return `<p class="muted small">No description.</p>`;
  const long = text.length > 600 && !OV.more;
  return `<div class="md ov-goal${long ? " clipped" : ""}">${md(long ? text.slice(0, 600) + "…" : text, taskFileDir(t))}</div>
    ${text.length > 600 ? `<button type="button" class="btn ghost xs" data-ov-more>${OV.more ? "Less" : "More"}</button>` : ""}`;
}

function ovProgress(t) {
  const acc = t.acceptance || [], list = t.checklist || [];
  if (!acc.length && !list.length) return "";
  const mark = (state) => state === "pass" ? `<span class="ov-mk ok">${ic("check")}</span>` : state === "fail"
    ? `<span class="ov-mk bad">${ic("x")}</span>` : `<span class="ov-mk"></span>`;
  const done = list.filter((c) => c.done).length;
  return `<section><h4>Progress</h4>
    ${acc.length ? `<div class="ov-list">${acc.map((a) => `<div title="${esc(a.evidence || "")}">${mark(a.state)}<span>${esc(a.text)}</span></div>`).join("")}</div>` : ""}
    ${list.length ? `<div class="ov-bar" title="Checklist ${done}/${list.length}"><i style="width:${Math.round(done / list.length * 100)}%"></i></div>
      <small class="muted">Checklist ${done} / ${list.length}${list.find((c) => !c.done) ? ` · next: ${esc(list.find((c) => !c.done).text)}` : ""}</small>` : ""}</section>`;
}

function ovAgents() {
  if (OV.members === null) return `<section><h4>Agents</h4><p class="muted small">Loading…</p></section>`;
  if (!OV.members.length) return `<section><h4>Agents</h4><p class="muted small">No agent on this task yet.</p></section>`;
  const label = { idle: "idle", busy: "working", attention: "needs input", reserved: "sending", starting: "starting",
    offline: "offline", unavailable: "unavailable", changed: "session ended" };
  return `<section><h4>Agents</h4><div class="ov-agents">${OV.members.map((m) => `<div class="ov-agent">
      ${avatar(m.agent || m.label, "xs")}<b>${esc(m.label)}</b><span class="muted small">${esc(m.node)}${m.model ? " · " + esc(m.model) : ""}</span>
      <span class="grow"></span><span class="sd ${esc(m.state)}"></span><small class="muted">${esc(label[m.state] || m.state)}</small></div>`).join("")}</div></section>`;
}

function renderOverview() {
  const t = state.tasks.find((x) => x.id === OV.id);
  if (!t || state.panel !== "overview") return t ? undefined : closePanel();
  const statusLabel = (STATUS.find(([k]) => k === t.status) || [, t.status])[1];
  const activity = t.activity.slice(-5).reverse();
  showPanel(`<div class="pn-h">${ic("tasks")}<b>Overview</b>
      <button type="button" class="icon-btn sm" id="pn-x" aria-label="Close overview">${ic("x")}</button></div>
    <div class="pn-b ov">
      <div><h3 class="ov-title">${esc(t.title)}</h3>
        <div class="pn-row"><span class="idchip">#${esc(t.id)}</span><span class="stsel ${esc(t.status)}">${esc(statusLabel)}</span>
          ${pchip(t.project)}${t.priority !== "medium" ? `<span class="mini prio-${t.priority}">${esc(t.priority)} priority</span>` : ""}
          ${t.due ? `<span class="mini">${ic("cal")}${esc(fmtDue(t.due))}</span>` : ""}</div></div>
      <div class="ov-actions"><a class="btn primary sm" href="#t/${encodeURIComponent(t.id)}">${ic("chat")}Open task</a>
        <button type="button" class="btn ghost sm" data-ov-details>${ic("edit")}Details</button>
        <span class="muted small hide-phone">Double-click a card to open it</span></div>
      <section><h4>Status</h4>${ovStatus(t)}</section>
      <section><h4>Goal</h4>${ovGoal(t)}</section>
      ${ovProgress(t)}
      ${ovAgents()}
      ${activity.length ? `<section><h4>Recent activity</h4><div class="ov-activity">${activity.map((a) =>
        `<div><small class="muted">${esc(a.ts ? ago(ovTime(a.ts) / 1000, " ago") : "")}</small><span>${esc(a.text)}</span></div>`).join("")}</div></section>` : ""}
    </div>`);
}

document.addEventListener("click", async (event) => {
  const panel = event.target.closest("#panel");
  if (!panel || state.panel !== "overview") return;
  if (event.target.closest("[data-ov-more]")) { OV.more = !OV.more; renderOverview(); }
  if (event.target.closest("[data-ov-details]")) openTask(OV.id);
  const ask = event.target.closest("[data-ov-ask]");
  if (ask) {
    ask.disabled = true;
    try {
      const r = await post(`/api/tasks/${encodeURIComponent(OV.id)}/summary`, {});
      toast(`Asked ${r.asked} on ${r.node}; the status updates when it answers`);
    } catch (e) { toast(e.message, true); ask.disabled = false; }
  }
});
