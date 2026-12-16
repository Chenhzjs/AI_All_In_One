"use strict";
/* Task page (#t/<id>): everything needed to get one task done, and nothing else.
 *
 *   header    title · status · the agents on the task (click one: name, model, effort, new session, remove)
 *             · context sharing on/off · Details (the full editor panel) · ⋯ (formal run, verify, file, delete)
 *   brief     one line (first line of the description, outcomes passed); click to read it all
 *   timeline  every member's conversation merged by time
 *   composer  type "@name" to choose who receives the message ("@all" sends to every idle agent)
 *
 * Uses app.js helpers (api, post, send, esc, ic, md, renderMessages, taskAgentAvatar, …). Data comes from
 * /api/tasks/<id>/chats (members) and each member's scoped session read; see task_chats.py.
 */
const TP = { id: "", members: [], pages: new Map(), timer: 0, target: "", sending: false, sig: "", briefOpen: false, files: [] };
const TP_POLL_MS = 2500;
const tpBusy = (m) => ["busy", "attention"].includes(m.state);
const tpUsable = (m) => !["offline", "unavailable", "changed", "starting"].includes(m.state);
const tpUrl = (m, extra = "") => `/api/nodes/${encodeURIComponent(m.node)}/sessions/${encodeURIComponent(m.session)}`
  + `?task_id=${encodeURIComponent(TP.id)}&participant=${encodeURIComponent(m.id)}${extra}`;
const tpTask = () => state.tasks.find((t) => t.id === TP.id);

function pageTask() {
  const id = decodeURIComponent(state.route.slice(2));
  const t = state.tasks.find((x) => x.id === id);
  if (!t) return `<div class="page"><div class="empty-w">Task ${esc(id)} was not found.</div></div>`;
  queueMicrotask(() => mountTaskPage(t));
  return `<section class="tp session" id="tp">
    <header class="tp-head">
      <button class="icon-btn" id="tp-back" title="Back to tasks" aria-label="Back">${ic("back")}</button>
      <div class="tp-title"><h1 id="tp-name"></h1><div class="tp-sub" id="tp-sub"></div></div>
      <div class="tp-members" id="tp-members" aria-label="Agents on this task"></div>
      <button class="icon-btn tp-share" id="tp-share"></button>
      <button class="btn ghost sm" id="tp-details" title="All task fields: outcomes, checklist, comments, activity">${ic("file")}<span class="lbl">Details</span></button>
      <div id="tp-more"></div>
    </header>
    <div class="tp-brief" id="tp-brief"></div>
    <div class="stage"><div id="tp-chat" class="chat"></div></div>
    <div class="dock">
      <div class="tp-suggest hidden" id="tp-suggest" role="listbox"></div>
      <form class="composer" id="tp-form">
        <div class="chips" id="tp-chips"></div>
        <textarea id="tp-input" rows="1" placeholder="Message the agents… (@ to choose who; paste or drop files)"></textarea>
        <div class="c-row">
          <button type="button" class="icon-btn" id="tp-attach" title="Attach files or images" aria-label="Attach files or images">${ic("clip")}</button>
          <input type="file" id="tp-file" multiple hidden>
          <span class="tp-to" id="tp-to"></span>
          <span class="hint" id="tp-hint"></span><span class="grow"></span>
          <button class="send" id="tp-send" type="submit" title="Send" aria-label="Send">${ic("send")}</button>
        </div>
      </form>
    </div></section>`;
}

function leaveTaskPage() {
  clearTimeout(TP.timer);
  TP.timer = 0;
  TP.id = "";
}

function mountTaskPage(t) {
  if (!$("#tp")) return;
  const fresh = TP.id !== t.id;
  Object.assign(TP, fresh ? { id: t.id, members: [], pages: new Map(), sig: "", briefOpen: false,
                              target: LS.get("aihub.tp-target:" + t.id, "") } : {});
  $("#tp-back").onclick = () => { location.hash = "tasks"; };
  $("#tp-details").onclick = () => openTask(t.id);
  $("#tp-share").onclick = toggleSharing;
  const input = $("#tp-input");
  input.oninput = () => { autoGrow(input); renderSuggestions(); renderComposer(); };
  input.onkeydown = onComposerKey;
  $("#tp-form").onsubmit = (e) => { e.preventDefault(); sendFromComposer(); };
  if (fresh) tpClearFiles();
  $("#tp-attach").onclick = () => $("#tp-file").click();
  $("#tp-file").onchange = (e) => { tpAddFiles(e.target.files); e.target.value = ""; };
  input.onpaste = (e) => { const files = [...(e.clipboardData?.files || [])]; if (files.length) { e.preventDefault(); tpAddFiles(files); } };
  const page = $("#tp");
  page.ondragover = (e) => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); page.classList.add("dropping"); } };
  page.ondragleave = (e) => { if (!page.contains(e.relatedTarget)) page.classList.remove("dropping"); };
  page.ondrop = (e) => { page.classList.remove("dropping"); if (e.dataTransfer?.files?.length) { e.preventDefault(); tpAddFiles(e.dataTransfer.files); } };
  renderFiles();
  $("#tp-chat").addEventListener("toggle", (e) => {
    const k = e.target.dataset?.k;
    if (k) e.target.open ? state.openTools.add(k) : state.openTools.delete(k);
  }, true);
  renderTaskHeader();
  renderComposer();
  pollTaskPage();
}

function autoGrow(el) { el.style.height = "auto"; el.style.height = Math.min(el.scrollHeight, window.innerHeight * 0.38) + "px"; }

/* ---------- header, brief ---------- */
function renderTaskHeader() {
  const t = tpTask();
  if (!t || !$("#tp")) return;
  $("#tp-name").textContent = t.title;
  const statuses = STATUS.map(([v, l]) => `<option value="${v}" ${t.status === v ? "selected" : ""}>${l}</option>`).join("");
  $("#tp-sub").innerHTML = `<span class="idchip">${esc(t.id)}</span>
    <select class="tp-status st-${esc(t.status)}" id="tp-status" aria-label="Status">${statuses}</select>
    ${t.project ? `<span class="muted">${esc(t.project)}</span>` : ""}`;
  $("#tp-status").onchange = (e) => patchTask(t.id, { status: e.target.value }).then(renderTaskHeader);
  const on = t.context_sharing !== "off";
  const share = $("#tp-share");
  share.classList.toggle("on", on);
  share.innerHTML = ic("link");
  share.title = on ? "Context sharing is on: agents may read each other's work on this task. Click to turn off."
    : "Context sharing is off: agents can't read each other's work. Click to turn on.";
  share.setAttribute("aria-pressed", String(on));
  $("#tp-more").innerHTML = moreMenu(`<button type="button" data-tp="run">${ic("send2")}Run with acceptance check</button>
    <button type="button" data-tp="verify">${ic("check")}Verify independently</button>
    <button type="button" data-tp="file">${ic("file")}Open task file</button>
    <button type="button" class="danger" data-tp="delete">${ic("trash")}Delete task</button>`, "More task actions");
  $$("[data-tp]", $("#tp-more")).forEach((b) => (b.onclick = () => taskMenuAction(b.dataset.tp, t)));
  renderBrief(t);
  renderMembers();
}

function renderBrief(t) {
  const first = (t.description || "").split("\n").find((l) => l.trim()) || "";
  const acc = t.acceptance || [], passed = acc.filter((a) => a.state === "pass").length;
  const outcome = acc.length ? `<span class="tp-out">${ic("check")}${passed}/${acc.length} outcomes</span>` : "";
  if (!first && !acc.length) { $("#tp-brief").innerHTML = ""; return; }
  $("#tp-brief").innerHTML = TP.briefOpen
    ? `<div class="tp-brief-full"><div class="md">${md(t.description || "")}</div>
        ${acc.length ? `<ol class="tp-acc">${acc.map((a) => `<li class="${esc(a.state)}">${esc(a.text)}</li>`).join("")}</ol>` : ""}
        <button class="btn ghost xs" id="tp-brief-toggle">Show less</button></div>`
    : `<button class="tp-brief-line" id="tp-brief-toggle"><span class="txt">${esc(first.replace(/^#+\s*/, ""))}</span>${outcome}</button>`;
  $("#tp-brief-toggle").onclick = () => { TP.briefOpen = !TP.briefOpen; renderBrief(t); };
}

async function taskMenuAction(action, t) {
  if (action === "run") return openAssign(t);
  if (action === "file") return previewFile(t.rel);
  if (action === "verify") {
    try { await post(`/api/tasks/${encodeURIComponent(t.id)}/verify`, {}); toast(`Verifying ${t.id}…`); }
    catch (e) { toast(e.message, true); }
    return;
  }
  if (action === "delete" && confirm(`Delete ${t.id} "${t.title}"? Its file is removed from the workspace.`)) {
    try { await send("DELETE", `/api/tasks/${encodeURIComponent(t.id)}`, {}); toast("Task deleted"); location.hash = "tasks"; refresh(); }
    catch (e) { toast(e.message, true); }
  }
}

async function toggleSharing() {
  const t = tpTask();
  if (!t) return;
  const next = t.context_sharing === "off" ? "on" : "off";
  const updated = await patchTask(t.id, { context_sharing: next });
  if (updated) toast(next === "on" ? "Agents can read each other's work on this task" : "Context sharing is off for this task");
  renderTaskHeader();
}

/* ---------- members ---------- */
function renderMembers() {
  const box = $("#tp-members");
  if (!box) return;
  const dot = (m) => `<span class="tp-dot ${tpBusy(m) ? "busy" : tpUsable(m) ? "ok" : "off"}"></span>`;
  box.innerHTML = TP.members.map((m) => `<details class="more-menu tp-member" data-member="${esc(m.id)}">
      <summary title="${esc(m.handle)} · ${esc(agentInfo(m).label)} on ${esc(m.node)}${m.model ? " · " + esc(m.model) : ""} · ${esc(m.state)}">
        ${taskAgentAvatar(m, "sm")}${dot(m)}</summary>
      <div class="more-items tp-member-card"></div></details>`).join("")
    + `<button class="icon-btn tp-add" id="tp-add" title="Add an agent to this task" aria-label="Add an agent">${ic("plus")}</button>`;
  $("#tp-add").onclick = () => openAddMember();
  $$(".tp-member", box).forEach((el) => el.addEventListener("toggle", () => {
    if (el.open) fillMemberCard(el, TP.members.find((m) => m.id === el.dataset.member));
  }));
}

function nodeOptions(node, preset) { return state.nodes.find((n) => n.name === node)?.agent_options?.[preset] || null; }
function optionSelect(id, values, current, label) {
  const list = [...new Set([...(values || []), ...(current ? [current] : [])])];
  return `<label class="tp-field"><span>${label}</span><select id="${id}"><option value="">Machine default</option>
    ${list.map((v) => `<option ${v === current ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
}

function fillMemberCard(el, m) {
  if (!m) return;
  const card = $(".tp-member-card", el);
  const opts = m.preset ? nodeOptions(m.node, m.preset) : Object.values(state.nodes.find((n) => n.name === m.node)?.agent_options || {})
    .find((o) => o.agent === m.agent);
  const configurable = opts && ["claude", "codex"].includes(m.agent) && m.kind === "tmux";
  card.innerHTML = `<div class="tp-card-head">${taskAgentAvatar(m, "sm")}<div><b>${esc(m.handle)}</b>
      <small class="muted">${esc(agentInfo(m).label)} on ${esc(m.node)} · ${esc(m.state)}</small></div></div>
    <label class="tp-field"><span>Name</span><input id="tpm-name" value="${esc(m.label)}" maxlength="48"></label>
    ${configurable ? `<div class="tp-row">${optionSelect("tpm-model", opts.models, m.model, "Model")}
      ${opts.efforts.length ? optionSelect("tpm-effort", opts.efforts, m.effort, "Effort") : ""}</div>
      <small class="muted">Changing these restarts the session and continues the same conversation.</small>` : ""}
    <div class="tp-card-actions"><button type="button" class="btn primary xs" id="tpm-save">Save</button><span class="grow"></span></div>
    <hr>
    <a href="${sessHash(m.node, m.session, TP.id, m.id)}">${ic("terminal")}Open its own chat &amp; terminal</a>
    ${m.kind === "tmux" ? `<button type="button" id="tpm-new">${ic("restore")}New session${m.previous ? ` <small class="muted">(${m.previous} earlier)</small>` : ""}</button>` : ""}
    <button type="button" class="danger" id="tpm-remove">${ic("x")}Remove from task</button>`;
  hydrateIcons(card);
  card.onclick = (e) => e.stopPropagation();
  $("#tpm-save", card).onclick = async () => {
    const body = {};
    const name = $("#tpm-name", card).value.trim();
    if (name !== m.label) body.label = name;
    if (configurable) {
      const model = $("#tpm-model", card).value, effort = $("#tpm-effort", card)?.value || "";
      if (model !== (m.model || "") || effort !== (m.effort || "")) Object.assign(body, { model, effort });
    }
    if (!Object.keys(body).length) { el.open = false; return; }
    if (body.model !== undefined) toast(`Restarting ${m.handle} with the new settings…`);
    await memberRequest("PATCH", `/chats/${encodeURIComponent(m.id)}`, body);
    el.open = false;
  };
  $("#tpm-remove", card).onclick = async () => {
    if (!confirm(`Remove ${m.handle} from ${TP.id}? Its session keeps running.`)) return;
    el.open = false;
    await memberRequest("DELETE", `/chats/${encodeURIComponent(m.id)}`, {});
  };
  const fresh = $("#tpm-new", card);
  if (fresh) fresh.onclick = () => { el.open = false; openAddMember(m); };
}

async function memberRequest(method, path, body) {
  try {
    const result = await send(method, `/api/tasks/${encodeURIComponent(TP.id)}${path}`, body);
    if (result?.participants) { TP.members = result.participants; renderMembers(); renderComposer(); }
    return result;
  } catch (e) { toast(e.message, true); return null; }
}

/* Add an agent: start a new session (machine, agent, model, effort, name), or link one that is already running. */
function openAddMember(replacing = null) {
  const nodes = state.nodes.filter((n) => n.tmux && (n.presets || []).length);
  const running = state.sessions.filter((s) => s.is_agent && s.kind === "tmux"
    && !TP.members.some((m) => m.node === s.node && m.session === s.id));
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog";
  const machine = replacing?.node || nodes[0]?.name || "";
  dlg.innerHTML = `<form method="dialog">
    <h3>${replacing ? `New session for ${esc(replacing.handle)}` : "Add an agent"}</h3>
    ${replacing ? "" : `<div class="seg tp-mode"><button type="button" data-mode="new" class="on">Start new</button>
      <button type="button" data-mode="link" ${running.length ? "" : "disabled"}>Use a running chat</button></div>`}
    <div data-pane="new">
      <div class="tp-row"><label class="tp-field"><span>Machine</span><select id="am-node" ${replacing ? "disabled" : ""}>
        ${nodes.map((n) => `<option ${n.name === machine ? "selected" : ""}>${esc(n.name)}</option>`).join("")}</select></label>
        <label class="tp-field"><span>Agent</span><select id="am-preset"></select></label></div>
      <div class="tp-row" id="am-opts"></div>
      ${replacing ? "" : `<label class="tp-field"><span>Name</span><input id="am-name" placeholder="e.g. Reviewer" maxlength="48"></label>`}
      <label class="tp-field"><span>First message <small class="muted">(optional: with it the agent starts working; without it, it reads the brief and waits for you)</small></span>
        <textarea id="am-text" rows="3" placeholder="e.g. Start with the design, then ask me before writing code"></textarea></label>
    </div>
    <div data-pane="link" class="hidden"><div class="tp-pick">${running.map((s) => `<label class="tp-pick-row">
      <input type="radio" name="am-run" value="${esc(s.node)}|${esc(s.id)}">${avatar(s, "sm")}
      <span><b>${esc(agentInfo(s).label)}</b> <small class="muted">${esc(s.node)} · ${esc(s.cwd || s.name)}${s.model ? " · " + esc(s.model) : ""}</small></span></label>`).join("")}</div></div>
    <p class="err" id="am-err"></p>
    <div class="tp-card-actions"><span class="grow"></span><button class="btn ghost sm" value="cancel">Cancel</button>
      <button class="btn primary sm" id="am-go" value="go">${replacing ? "Start new session" : "Add"}</button></div></form>`;
  document.body.append(dlg);
  hydrateIcons(dlg);
  let mode = "new";
  const fillPresets = () => {
    const n = nodes.find((x) => x.name === $("#am-node", dlg).value);
    const presets = n?.presets || [];
    const want = replacing?.preset || presets.find((p) => p === "claude") || presets[0];
    $("#am-preset", dlg).innerHTML = presets.map((p) => `<option ${p === want ? "selected" : ""}>${esc(p)}</option>`).join("");
    if (replacing) $("#am-preset", dlg).disabled = Boolean(replacing.preset);
    fillOpts();
  };
  const fillOpts = () => {
    const opts = nodeOptions($("#am-node", dlg).value, $("#am-preset", dlg).value);
    $("#am-opts", dlg).innerHTML = opts ? optionSelect("am-model", opts.models, replacing?.model, "Model")
      + (opts.efforts.length ? optionSelect("am-effort", opts.efforts, replacing?.effort, "Effort") : "") : "";
  };
  $("#am-node", dlg).onchange = fillPresets;
  $("#am-preset", dlg).onchange = fillOpts;
  fillPresets();
  $$("[data-mode]", dlg).forEach((b) => (b.onclick = () => {
    mode = b.dataset.mode;
    $$("[data-mode]", dlg).forEach((x) => x.classList.toggle("on", x === b));
    $$("[data-pane]", dlg).forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== mode));
  }));
  dlg.onclose = () => dlg.remove();
  $("#am-go", dlg).onclick = async (e) => {
    e.preventDefault();
    const go = $("#am-go", dlg);
    go.disabled = true; $("#am-err", dlg).textContent = "";
    try {
      let result;
      if (mode === "link") {
        const pick = $("input[name=am-run]:checked", dlg)?.value;
        if (!pick) throw new Error("Choose a running chat.");
        const [node, ...rest] = pick.split("|");
        result = await post(`/api/tasks/${encodeURIComponent(TP.id)}/chats`, { node, session: rest.join("|") });
      } else {
        go.textContent = "Starting…";
        result = await post(`/api/tasks/${encodeURIComponent(TP.id)}/members`, {
          node: $("#am-node", dlg).value, preset: $("#am-preset", dlg).value,
          model: $("#am-model", dlg)?.value || "", effort: $("#am-effort", dlg)?.value || "",
          name: $("#am-name", dlg)?.value || "", text: $("#am-text", dlg).value, replace: replacing?.id || "" });
      }
      TP.members = result.participants || TP.members;
      if (result.participant) setTarget(result.participant.id);
      renderMembers(); renderComposer(); dlg.close(); pollTaskPage();
    } catch (err) {
      $("#am-err", dlg).textContent = err.message;
      go.disabled = false; go.textContent = replacing ? "Start new session" : "Add";
    }
  };
  dlg.showModal();
}

/* ---------- timeline ---------- */
async function pollTaskPage() {
  clearTimeout(TP.timer);
  const id = TP.id;
  if (!id || !$("#tp")) return;
  try {
    const data = await api(`/api/tasks/${encodeURIComponent(id)}/chats`);
    if (TP.id !== id) return;
    TP.members = data.participants || [];
    if (!$("#tp .tp-member[open]")) renderMembers();
    await Promise.all(TP.members.filter(tpUsable).map(async (m) => {
      try {
        // The screen too while the agent waits for an answer: the question is only on its terminal.
        const page = await api(tpUrl(m, !m.readable ? "&limit=1&screen=1" : m.state === "attention" ? "&limit=80&screen=1" : "&limit=80&screen=0"));
        TP.pages.set(m.id, page);
      } catch { /* keep the last page; the member's dot shows its state */ }
    }));
    if (TP.id === id) { renderTimeline(); renderComposer(); }
  } catch (e) {
    if (TP.id === id) $("#tp-hint").textContent = e.message;
  }
  if (TP.id === id) TP.timer = setTimeout(pollTaskPage, TP_POLL_MS);
}

function renderTimeline() {
  const chat = $("#tp-chat");
  if (!chat) return;
  const merged = [], screens = [];
  TP.members.forEach((m, order) => {
    const page = TP.pages.get(m.id);
    if (!page) return;
    if (!m.readable) { if (page.screen) screens.push({ m, screen: page.screen }); return; }
    (page.messages || []).forEach((msg, i) => merged.push({ ...msg, text: msg.role === "user" ? tpUserText(msg.text) : msg.text, taskParticipant: m,
      taskKey: `${m.id}:${(page.first || 0) + i}`, _t: taskTimelineTime(msg.ts) ?? 0, _o: order, _i: i }));
  });
  merged.sort((a, b) => a._t - b._t || a._o - b._o || a._i - b._i);
  const busy = TP.members.filter((m) => m.state === "busy"), asking = TP.members.filter((m) => m.state === "attention");
  const sig = JSON.stringify([merged.map((x) => x.taskKey + x.text.length), screens.map((s) => s.screen.length),
                              busy.map((m) => m.id), asking.map((m) => [m.id, TP.pages.get(m.id)?.screen || ""])]);
  if (sig === TP.sig) return;
  TP.sig = sig;
  const atBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 120;
  let html = merged.length || screens.length ? renderMessages(merged, "idle", TP.members[0], false, null, 0) : "";
  html += screens.map(({ m, screen }) => `<div class="turn assistant">${taskAgentAvatar(m)}<div class="body">
    <div class="msg-agent-name">${esc(m.handle)} <small class="muted">terminal screen</small></div>
    <pre class="tp-screen">${esc(screen.split("\n").filter((l) => l.trim()).slice(-14).join("\n"))}</pre></div></div>`).join("");
  html += busy.map((m) => `<div class="typing">${taskAgentAvatar(m)}<span class="dots"><span></span><span></span><span></span></span>${esc(m.handle)} is working…</div>`).join("");
  html += asking.map((m) => tpAskCard(m, TP.pages.get(m.id)?.screen || "")).join("");
  chat.innerHTML = html || tpEmpty();
  hydrateIcons(chat);
  $$("[data-tp-key]", chat).forEach((b) => (b.onclick = () => tpKey(b.dataset.tpMember, b.dataset.tpKey, b)));
  const add = $("#tp-empty-add", chat);
  if (add) add.onclick = () => openAddMember();
  if (atBottom) chat.scrollTop = chat.scrollHeight;
}

/* What you wrote, without the notes AIHub adds for the agents (task brief, context-sharing note). */
/* An agent waiting in its terminal (a menu, a permission question): show the question and answer it from here. */
function tpAskCard(m, screen) {
  const lines = screen.split("\n").map((l) => l.replace(/\s+$/, "")).filter((l) => l.trim() && !/^[\s─━═╌-]+$/.test(l));
  const tail = lines.slice(-16);
  const options = tail.map((l) => l.match(/^\s*[❯›>]?\s*([1-5])\.\s+(.+)$/)).filter(Boolean);
  const key = (k, label, cls = "ghost") => `<button type="button" class="btn ${cls} xs" data-tp-member="${esc(m.id)}" data-tp-key="${k}">${label}</button>`;
  return `<div class="tp-ask">${ic("alert")}<div class="tp-ask-b"><b>${esc(m.handle)} is waiting for your answer</b>
      ${tail.length ? `<pre class="tp-screen">${esc(tail.join("\n"))}</pre>` : ""}
      <div class="tp-ask-keys">${options.map(([, n, text]) => key(n, `${n}. ${esc(text.slice(0, 60))}`, "soft")).join("")}
        ${key("Enter", "Enter")}${key("Escape", "Esc")}
        <a class="btn ghost xs" href="${sessHash(m.node, m.session, TP.id, m.id)}">Open terminal</a></div></div></div>`;
}

async function tpKey(memberId, keyName, button) {
  const m = TP.members.find((x) => x.id === memberId);
  if (!m) return;
  button.disabled = true;
  try {
    await api(tpUrl(m).replace("?", "/keys?"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keys: [keyName] }) });
  } catch (e) { toast(e.message, true); }
  setTimeout(pollTaskPage, 400);  // show what the agent does next
}

function tpUserText(text) {
  // AIHub's notes to the agent (context, status request, scope, wait) are not what the user wrote.
  let out = (text || "").replace(/\n*\[AIHub task context: T-\d+\][^\n]*\n[^\n]*/g, "")
    .replace(/\n*\[AIHub task status\][^\n]*/g, "");
  if (/^\[AIHub task T-\d+\]/.test(out)) {
    const rest = out.includes("\nTask file: ") ? out.split(/\nTask file: [^\n]*\n?/)[1] || "" : "";
    out = "*Task brief*" + (rest.trim() ? "\n\n" + rest.replace(/^Scope: [^\n]*\n?/m, "").replace(/^Don't start on the task yet\.[^\n]*\n?/m, "").trim() : "");
  }
  return out.trim() || text;
}

function tpEmpty() {
  return TP.members.length
    ? `<div class="chat-empty"><h3>Ready</h3><div>Write a message below. Start with @name to choose who gets it.</div></div>`
    : `<div class="chat-empty"><h3>No agents on this task yet</h3><div>Add one: it gets the task brief and starts working.</div>
       <button class="btn primary sm" id="tp-empty-add">${ic("plus")}Add an agent</button></div>`;
}

/* ---------- composer: @mentions ---------- */
function setTarget(id) { TP.target = id; LS.set("aihub.tp-target:" + TP.id, id); renderComposer(); }
function currentTarget() {
  if (TP.target === "all") return "all";
  return TP.members.find((m) => m.id === TP.target) || TP.members.find(tpUsable) || null;
}

function renderComposer() {
  const to = $("#tp-to");
  if (!to) return;
  const target = currentTarget();
  to.innerHTML = target === "all" ? `<span class="tp-chip">${ic("layers")}@all</span>`
    : target ? `<span class="tp-chip">${taskAgentAvatar(target, "xs")}${esc(target.handle)}</span>` : "";
  to.title = "Type @ at the start of a message to choose who gets it";
  const text = $("#tp-input").value.trim();
  const blocked = target && target !== "all" && !tpUsable(target);
  const uploading = TP.files.some((f) => !f.complete);
  $("#tp-send").disabled = TP.sending || (!text && !TP.files.length) || uploading || !target || blocked;
  $("#tp-hint").textContent = TP.sending ? "Sending…" : uploading ? "Uploading files…" : !TP.members.length ? "Add an agent first"
    : blocked ? `${target.handle} is ${target.state}` : target !== "all" && tpBusy(target) ? `${target.handle} is working; it gets this when idle`
    : TP.members.length > 1 ? "@ to switch" : "";
}

/* ---- attachments: uploaded resumably to the hub while you type (chat_uploads.py), sent as upload_ids; the receiving
 * node downloads them and adds their local paths (Claude Code shows images as attachments). ---- */
const TP_CHUNK = 1024 * 1024;

function tpAddFiles(list) {
  for (const file of [...list]) {
    const item = { file, id: chatRequestId(), size: file.size, offset: 0, complete: false, error: "",
                   thumb: /^image\//.test(file.type) ? URL.createObjectURL(file) : "" };
    TP.files.push(item);
    tpUpload(item);
  }
  renderFiles();
  renderComposer();
}

function tpClearFiles() {
  for (const item of TP.files) { item.cancelled = true; if (item.thumb) URL.revokeObjectURL(item.thumb); }
  TP.files = [];
}

async function tpUpload(item) {
  const path = `/api/chat-uploads/${item.id}`;
  const accept = (r) => { item.offset = r.offset; item.complete = r.complete; renderFiles(); renderComposer(); };
  item.error = "";
  try {
    accept(await api("/api/chat-uploads", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: item.id, name: item.file.name, size: item.size }) }));
    while (!item.complete && !item.cancelled) {
      const at = item.offset;
      accept(await api(`${path}?offset=${at}`, { method: "PATCH", headers: { "Content-Type": "application/octet-stream" },
        body: item.file.slice(at, at + TP_CHUNK) }));
      if (!item.complete && item.offset <= at) throw new Error("The upload did not advance.");
    }
  } catch (e) {
    try { accept(await api(path)); } catch { /* keep what we know */ }  // the hub may have taken the chunk
    if (!item.complete) { item.error = e.message; renderFiles(); renderComposer(); }
  }
}

function renderFiles() {
  const box = $("#tp-chips");
  if (!box) return;
  box.innerHTML = TP.files.map((item, i) => {
    const pct = Math.min(100, Math.floor(100 * item.offset / Math.max(1, item.size)));
    const status = item.complete ? "Ready" : item.error ? `Interrupted · ${pct}%` : `Uploading · ${pct}%`;
    return `<div class="chip tp-file">${item.thumb ? `<img class="th" src="${item.thumb}" alt="">` : `<span class="th">${ic("file")}</span>`}
      <span class="chip-copy"><span class="nm" title="${esc(item.file.name)}">${esc(item.file.name)}</span>
        <span class="chip-source">${esc(status)}</span>${item.complete ? "" : `<span class="tp-bar"><i style="width:${pct}%"></i></span>`}</span>
      ${item.error ? `<button type="button" data-tp-retry="${i}" title="${esc(item.error)}">Retry</button>` : ""}
      <button type="button" data-tp-remove="${i}" aria-label="Remove ${esc(item.file.name)}">${ic("x")}</button></div>`;
  }).join("");
  hydrateIcons(box);
  $$("[data-tp-remove]", box).forEach((b) => (b.onclick = () => {
    const [item] = TP.files.splice(+b.dataset.tpRemove, 1);
    item.cancelled = true;
    if (item.thumb) URL.revokeObjectURL(item.thumb);
    renderFiles(); renderComposer();
  }));
  $$("[data-tp-retry]", box).forEach((b) => (b.onclick = () => tpUpload(TP.files[+b.dataset.tpRetry])));
}

function mentionQuery() {
  const input = $("#tp-input");
  const before = input.value.slice(0, input.selectionStart);
  const m = before.match(/(?:^|\s)@([\w-]*)$/);
  return m ? m[1].toLowerCase() : null;
}

function renderSuggestions() {
  const box = $("#tp-suggest"), q = mentionQuery();
  const options = q === null ? [] : [...TP.members.map((m) => ({ id: m.id, handle: m.handle, m })),
    ...(TP.members.length > 1 ? [{ id: "all", handle: "@all" }] : [])].filter((o) => o.handle.slice(1).includes(q));
  box.classList.toggle("hidden", !options.length);
  box.innerHTML = options.map((o, i) => `<button type="button" class="${i === 0 ? "on" : ""}" data-pick="${esc(o.id)}">
    ${o.m ? taskAgentAvatar(o.m, "xs") : ic("layers")}<b>${esc(o.handle)}</b>
    <small class="muted">${o.m ? `${esc(agentInfo(o.m).label)} on ${esc(o.m.node)}${o.m.model ? " · " + esc(o.m.model) : ""}` : "every idle agent"}</small></button>`).join("");
  $$("[data-pick]", box).forEach((b) => (b.onmousedown = (e) => { e.preventDefault(); pickMention(b.dataset.pick); }));
}

function pickMention(id) {
  const input = $("#tp-input"), pos = input.selectionStart;
  const before = input.value.slice(0, pos).replace(/(^|\s)@[\w-]*$/, "$1");
  input.value = before + input.value.slice(pos);
  input.setSelectionRange(before.length, before.length);
  setTarget(id);
  renderSuggestions();
  input.focus();
}

function onComposerKey(e) {
  const box = $("#tp-suggest");
  if (!box.classList.contains("hidden")) {
    const items = $$("[data-pick]", box), at = items.findIndex((b) => b.classList.contains("on"));
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = items[(at + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
      items.forEach((b) => b.classList.toggle("on", b === next));
      return;
    }
    if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); pickMention(items[Math.max(at, 0)].dataset.pick); return; }
    if (e.key === "Escape") { box.classList.add("hidden"); return; }
  }
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendFromComposer(); }
}

async function sendFromComposer() {
  const input = $("#tp-input");
  let text = input.value.trim();
  // "@name message" typed in one go also picks the recipient
  const lead = text.match(/^@([\w-]+)\s+/);
  if (lead) {
    const hit = lead[1] === "all" ? "all" : TP.members.find((m) => m.handle.slice(1) === lead[1].toLowerCase())?.id;
    if (hit) { setTarget(hit); text = text.slice(lead[0].length); }
  }
  const target = currentTarget();
  if ((!text && !TP.files.length) || !target || TP.sending || TP.files.some((f) => !f.complete)) return;
  const uploadIds = TP.files.map((f) => f.id);
  const targets = target === "all" ? TP.members.filter((m) => tpUsable(m) && !tpBusy(m)) : [target];
  if (!targets.length) { toast("No agent is idle right now.", true); return; }
  TP.sending = true; renderComposer();
  const failed = [];
  for (const m of targets) {
    try { await api(tpUrl(m).replace("?", "/send?"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, upload_ids: uploadIds }) }); }
    catch (e) { failed.push(`${m.handle}: ${e.message}`); }
  }
  TP.sending = false;
  if (failed.length < targets.length) { input.value = ""; autoGrow(input); tpClearFiles(); renderFiles(); }
  if (failed.length) toast(failed.join(" · "), true);
  renderComposer();
  pollTaskPage();
}
