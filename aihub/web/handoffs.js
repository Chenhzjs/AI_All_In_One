"use strict";

// The index is metadata only. Read the original exchange on demand, without
// opening a retry or sending anything to either participant.
function pageHandoffs() {
  const current = $("#handoffs-page");
  if (liveRedrawing && current) {
    current.reloadHandoffs();
    return;
  }
  return asyncPage("Handoffs", async () => `<div class="page" id="handoffs-page">
    <div class="ph"><div><h1>Handoffs</h1><p>Agent requests, replies and saved handoff notes across tasks.</p></div>
      <div class="acts"><label class="hsearch">${ic("search")}<input type="search" aria-label="Filter handoffs"
        placeholder="Agent, task or project…"></label>
        <select aria-label="Activity type"><option value="all">All activity</option><option value="active">In progress</option>
          <option value="delivered">Delivered</option><option value="issues">Issues</option>
          <option value="notes">Saved notes</option></select></div></div>
    <div class="card"><div class="card-h">${ic("handoff")}<h2>Recent activity</h2>
      <span class="sub" role="status"></span><button class="btn ghost sm go" type="button">Refresh</button></div>
      <div class="card-b wl" id="handoff-items"><div class="empty-w">Loading activity…</div></div></div>
  </div>`);
}

function handoffInfo(x) {
  const replying = ["queued", "delivering", "confirming", "delivered"].includes(x.status)
    || (x.direction === "reply" && !["waiting", "sending"].includes(x.status));
  const status = x.status === "blocked" ? (x.direction === "reply" ? "Reply blocked" : "Question blocked")
    : TP_EXCHANGE_STATUS[x.status] || x.status;
  return {from:replying ? x.to : x.from, to:replying ? x.from : x.to, label:status + (x.dismissed ? " · Dismissed" : "")};
}

function handoffRow(row, index) {
  const {x, note, kind, from, to, label, time, title, project} = row;
  const color = kind === "active" ? "busy" : kind === "issues" ? "attention" : kind === "delivered" ? "ok" : "idle";
  const desc = note ? x.note || x.title || x.rel : x.detail;
  return `<article class="ho-item">
    <div class="ho-route"><strong>${esc(from)} → ${esc(to)}</strong>
      <span class="pill ${color}">${esc(label)}</span></div>
    <div class="ho-task">${x.task ? `<a href="${taskPageHash(x.task)}">${esc(x.task)} · ${esc(title || "Open task")}</a>` : ""}
      ${project ? `<span>${pchip(project)}</span>` : ""}</div>
    ${desc ? `<div class="ho-reason" dir="auto">${esc(desc)}</div>` : ""}
    <time class="muted small" title="${esc(new Date(time * 1000).toLocaleString())}">${ago(time," ago")}</time>
    <button class="btn soft sm" type="button" ${note ? `data-preview="${esc(x.rel)}"` : `data-exchange="${index}" aria-haspopup="dialog"`}>
      ${note ? "Open note" : "View details"}</button>
  </article>`;
}

function bindHandoffsPage(page) {
  const search = $('input[type=search]', page), filter = $("select", page), list = $("#handoff-items", page);
  const count = $("[role=status]", page), refresh = $(".card-h button", page);
  let rows = [], request = 0, unavailable = false;
  function entry(x, note) {
    const task = state.tasks.find(t => t.id === x.task);
    const title = note ? task?.title : x.title, project = x.project || task?.project;
    const kind = note ? "notes" : TP_EXCHANGE_ACTIVE.has(x.status) ? "active"
      : ["blocked", "expired", "uncertain"].includes(x.status) && !x.dismissed ? "issues" : x.status;
    const who = side => agentInfo(x[side]).label + (x[side+"_node"] ? " on " + x[side+"_node"] : "");
    const info = note ? {from:who("from"), to:who("to"), label:"Saved note"} : handoffInfo(x);
    const content = [x.from, x.to, x.task, title, project, project && projTitle(project), info.label, x.detail,
      note && x.note, note && x.title, note && x.from_node, note && x.to_node].filter(Boolean).join(" ").toLowerCase();
    return {x, note, kind, ...info, content, title, project, time:toSec(note ? x.mtime : x.updated || x.created)};
  }
  function draw() {
    const query = search.value.trim().toLowerCase();
    const visible = rows.filter(r => (filter.value === "all" || r.kind === filter.value) && r.content.includes(query));
    count.textContent = visible.length === rows.length ? rows.length : `${visible.length} of ${rows.length}`;
    const warning = unavailable ? `<div class="empty-w" role="alert">Task exchanges are unavailable. Refresh to try again.</div>` : "";
    const empty = rows.length ? "No matching activity." : unavailable ? "" : "No agent exchanges or handoff notes yet.";
    list.innerHTML = warning + (visible.map(handoffRow).join("") || (empty ? `<div class="empty-w">${empty}</div>` : ""));
    $$("[data-preview]", list).forEach(b => b.onclick = () => previewFile(b.dataset.preview));
    $$("[data-exchange]", list).forEach(b => b.onclick = () => showHandoff(page, visible[b.dataset.exchange]));
  }
  async function load() {
    const ticket = ++request;
    refresh.disabled = true;
    const result = await api("/api/task-exchanges", {cache:"no-store"}).catch(() => null);
    if (!page.isConnected || ticket !== request) return;
    unavailable = !Array.isArray(result?.items);
    rows = [...(unavailable ? [] : result.items.map(x => entry(x, false))), ...state.handoffs.map(x => entry(x, true))]
      .sort((a,b) => b.time - a.time);
    refresh.disabled = false;
    draw();
  }
  search.oninput = filter.onchange = draw;
  refresh.onclick = page.reloadHandoffs = load;
  load();
}

async function showHandoff(page, {x, label}) {
  if ($("dialog[open]", page)) return;
  const dialog = document.createElement("dialog");
  dialog.className = "tp-dialog tp-relay-dialog";
  dialog.setAttribute("aria-labelledby", "handoff-heading");
  dialog.innerHTML = `<header><h3 class="grow" id="handoff-heading">${esc(x.task)} · ${esc(label)}</h3>
    <button class="icon-btn sm" type="button" aria-label="Close">${ic("x")}</button></header>
    <div class="tp-relay-messages" tabindex="0"></div>
    <footer><span class="grow" role="status">Loading exchange…</span>
      <a class="btn soft sm" href="${taskPageHash(x.task)}">Open task</a></footer>`;
  page.append(dialog);
  $("button", dialog).onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  const url = `/api/tasks/${encodeURIComponent(x.task)}/exchanges/${encodeURIComponent(x.id)}?view=handoff`;
  const result = await api(url, {cache:"no-store"}).catch(() => null);
  if (!dialog.isConnected || !dialog.open) return;
  const message = (heading, body) => typeof body === "string" && body.trim()
    ? `<section><b>${esc(heading)}</b><div dir="auto">${esc(body)}</div></section>` : "";
  const content = message(`Request from ${x.from}`, result?.question) + message(`Reply from ${x.to}`, result?.reply);
  $(".tp-relay-messages", dialog).innerHTML = content;
  $("[role=status]", dialog).textContent = !result ? "Couldn’t load this exchange. Check the task chat."
    : result.reason || x.detail || (content ? "" : "Messages unavailable. Check the task chat.");
}
