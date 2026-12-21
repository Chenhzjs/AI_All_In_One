"use strict";
/* Task page (#t/<id>): everything needed to get one task done, and nothing else.
 *
 *   header    title · status · the agents on the task (click one: name, model, effort, new session, remove)
 *             · linked history · context sharing on/off · Details (the full editor panel) · ⋯ (formal run, verify, file, delete)
 *   brief     one line (first line of the description, outcomes passed); click to read it all
 *   timeline  every member's conversation merged by time
 *   composer  type "@name" to choose who receives the message ("@all" sends to every idle agent)
 *
 * Uses app.js helpers (api, post, send, esc, ic, md, renderMessages, taskAgentAvatar, …). Data comes from
 * /api/tasks/<id>/chats (members) and each member's scoped session read; see task_chats.py.
 */
// The request can finish after its composer has been unmounted. Keep one draft per task in this tab only.
const tpDrafts = new Map();
const TP = {
  id: "", members: [], links: [], pages: new Map(), readErrors: new Set(), timer: 0, pollRevision: 0,
  target: "", sig: "", briefOpen: false, draft: null, liveTimer: 0, liveReads: null,
  get sending() { return !!this.draft?.sending; },
  get files() { return this.draft?.files || []; }
};
const TP_POLL_MS = 2500;
const tpBusy = (m) => ["busy", "attention"].includes(m.state);
const tpUsable = (m) => !["offline", "unavailable", "changed", "starting"].includes(m.state);
const tpSaved = taskMemberHasHistory;
// History is scoped to a task member. It must never grant access to a stale pane or a send route.
const tpReaderMember = (node, session, id) => resolveTaskMember(TP.members, node, session, id);
const tpUrl = (m, extra = "") => `/api/nodes/${encodeURIComponent(m.node)}/sessions/${encodeURIComponent(m.session)}`
  + `?task_id=${encodeURIComponent(TP.id)}&participant=${encodeURIComponent(m.id)}${extra}`;
const tpReadUrl = (m, params, screen = false) => tpSaved(m)
  ? `/api/tasks/${encodeURIComponent(TP.id)}/chats/${encodeURIComponent(m.id)}/history?${params}`
  : tpUrl(m, `&screen=${screen ? 1 : 0}&${params}`);
const tpTask = () => state.tasks.find((t) => t.id === TP.id);
const tpLead = () => TP.members.find(m => m.lead);

function pageTask() {
  const id = decodeURIComponent(state.route.slice(2));
  if (TP.id) leaveTaskPage();
  const t = state.tasks.find((x) => x.id === id);
  if (!t) return `<div class="page"><div class="empty-w">Task ${esc(id)} was not found.</div></div>`;
  queueMicrotask(() => mountTaskPage(t));
  return `<section class="tp session" id="tp">
    <nav id="tp-switch" class="task-shortcuts" aria-label="Switch task"></nav>
    <header class="tp-head">
      <button class="icon-btn" id="tp-back" title="Back to tasks" aria-label="Back">${ic("back")}</button>
      <div class="tp-title"><h1 id="tp-name"></h1><div class="tp-sub" id="tp-sub"></div></div>
      <div class="tp-members" id="tp-members" aria-label="Agents on this task"></div>
      <button class="btn ghost sm hidden" id="tp-links" title="Search and link local Codex chats">${ic("chat")}<span class="lbl">Linked chats</span><span id="tp-link-count"></span></button>
      <button type="button" class="btn ghost sm hidden" id="tp-discuss" aria-haspopup="dialog" aria-label="Discuss" title="Start a discussion">${ic("discuss")}<span>Discuss</span></button>
      <button class="icon-btn tp-share" id="tp-share"></button>
      <button class="btn ghost sm" id="tp-details" title="All task fields: outcomes, checklist, comments, activity">${ic("file")}<span class="lbl">Details</span></button>
      <div id="tp-more"></div>
    </header>
    <div id="tp-launch-slot"></div>
    <div class="tp-brief" id="tp-brief"></div>
    <div id="tp-isolation" class="iso-bar hidden"></div>
    <details class="tp-relay hidden" id="tp-relay" aria-label="Agent collaboration">
      <summary><span aria-live="polite"></span>${ic("chev")}</summary>
      <div class="tp-relay-list"></div>
    </details>
    <section id="tp-discussion" class="hidden" aria-label="Discussion">
      <button type="button" id="tp-discuss-open" aria-haspopup="dialog">
        <span class="td-symbol">${ic("discuss")}</span>
        <span class="td-name"><span class="td-label"></span><b></b></span>
        <span class="td-open-hint"></span>${ic("chev")}
      </button>
      <a class="btn ghost xs td-roundtable" href="#discuss/${encodeURIComponent(t.id)}" title="Open roundtable" aria-label="Open roundtable">${ic("discuss")}<span>Roundtable</span></a>
      <div class="td-controls"></div>
    </section>
    <div class="stage"><div id="tp-chat" class="chat"></div></div>
    <div class="dock">
      <div class="tp-suggest hidden" id="tp-suggest" role="listbox"></div>
      <form class="composer" id="tp-form">
        <div class="chips" id="tp-chips"></div>
        <div class="small muted hidden" id="tp-image-note">${esc(isolatedImageNotice)}</div>
        <textarea id="tp-input" rows="1" placeholder="Message the agents… (@ to choose who; paste or drop files)"></textarea>
        ${followupNotice("tp-followup")}
        <div class="c-row">
          <button type="button" class="icon-btn" id="tp-attach" title="Attach files or images" aria-label="Attach files or images">${ic("clip")}</button>
          <input type="file" id="tp-file" multiple hidden>
          <span class="tp-to" id="tp-to"></span>
          <select id="tp-followup" class="hidden" aria-label="When to send this message">
            <option value="steer">Steer current turn</option>
            <option value="queue">Queue next turn</option>
          </select>
          <span class="hint" id="tp-hint"></span><span class="grow"></span>
          <button class="send" id="tp-send" type="submit" title="Send" aria-label="Send">${ic("send")}</button>
        </div>
      </form>
    </div></section>`;
}

function leaveTaskPage() {
  if (!TP.id) return;
  const draft = TP.draft, input = $("#tp-input");
  if (input) draft.text = input.value;
  if (!draft.text && !draft.files.length && !draft.sending) tpDrafts.delete(TP.id);
  TP.draft = null;
  TP.launch?.dispose();
  TP.launch = null;
  TP.discussion?.close();
  TP.discussion = null;
  ++TP.pollRevision;
  stopTaskLive();
  $("#tp-link-dialog")?.close();
  $(".tp-relay-dialog[open]")?.close();
  clearTimeout(TP.timer);
  TP.timer = 0;
  TP.id = "";
}

function mountTaskPage(t) {
  if (!$("#tp") || state.route !== "t/" + t.id) return;
  const draft = tpDrafts.get(t.id) || {text:"", files:[], sending:false, recipient:null};
  tpDrafts.set(t.id, draft);
  Object.assign(TP, { id: t.id, members: [], links: [], pages: new Map(), readErrors: new Set(), sig: "", briefOpen: false,
                      draft, target: draft.recipient?.id || LS.get("aihub.tp-target:" + t.id, "") });
  TP.launch = mountLaunchPrompts();
  TP.discussion = mountDiscussion();
  renderTaskShortcuts("t");
  $("#tp-back").onclick = () => { location.hash = "tasks"; };
  $("#tp-details").onclick = () => openTask(t.id);
  $("#tp-share").onclick = toggleSharing;
  $("#tp-links").onclick = openTaskLinks;
  const input = $("#tp-input");
  input.value = draft.text;
  if (input.value) autoGrow(input);
  $("#tp-followup").onchange = renderComposer;
  input.oninput = () => { autoGrow(input); renderSuggestions(); renderComposer(); };
  input.onkeydown = onComposerKey;
  $("#tp-form").onsubmit = (e) => { e.preventDefault(); sendFromComposer(); };
  const filePicker = $("#tp-file");
  let copyChoice = null;
  $("#tp-attach").onclick = e => {
    const choice = tpAttachmentChoice(() => { copyChoice = choice; filePicker.click(); });
    if (choice.session && !e.altKey) selectAttachments(choice);
    else choice.copy();
  };
  filePicker.onchange = e => {
    if (!copyChoice || copyChoice.current()) tpAddFiles(e.target.files);
    copyChoice = null;
    e.target.value = "";
  };
  const transfer = data => {
    const choice = tpAttachmentChoice();
    if (choice.session) selectAttachments(choice, data);
    else tpAddFiles(data.files);
  };
  input.onpaste = e => { if (e.clipboardData?.files?.length) { e.preventDefault(); transfer(e.clipboardData); } };
  const page = $("#tp");
  page.ondragover = (e) => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); page.classList.add("dropping"); } };
  page.ondragleave = (e) => { if (!page.contains(e.relatedTarget)) page.classList.remove("dropping"); };
  page.ondrop = (e) => { page.classList.remove("dropping"); if (e.dataTransfer?.files?.length) { e.preventDefault(); transfer(e.dataTransfer); } };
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
  if (t.context_sharing === "off") TP.discussion?.update(null);
  const statuses = STATUS.map(([v, l]) => `<option value="${v}" ${t.status === v ? "selected" : ""}>${l}</option>`).join("");
  $("#tp-sub").innerHTML = `<span class="idchip">${esc(t.id)}</span>
    <select class="tp-status st-${esc(t.status)}" id="tp-status" aria-label="Status">${statuses}</select>
    ${t.project ? `<span class="muted">${esc(t.project)}</span>` : ""}`;
  $("#tp-status").onchange = (e) => patchTask(t.id, { status: e.target.value }).then(renderTaskHeader);
  const on = t.context_sharing !== "off";
  const share = $("#tp-share");
  share.classList.toggle("on", on);
  share.innerHTML = ic("link");
  const context = state.nodes.some((n) => n.codex_history) ? "other agents' work and linked chats" : "other agents' work";
  share.title = on ? `Task agents may read ${context}. Click to turn sharing off.`
    : `Sharing is off. Click to let task agents read ${context}.`;
  share.setAttribute("aria-pressed", String(on));
  $("#tp-more").innerHTML = moreMenu(`<button type="button" data-tp="run">${ic("send2")}Run with acceptance check</button>
    <button type="button" data-tp="verify">${ic("check")}Verify independently</button>
    <button type="button" data-tp="file">${ic("file")}Open task file</button>
    <button type="button" class="danger" data-tp="delete">${ic("trash")}Delete task</button>`, "More task actions");
  $$("[data-tp]", $("#tp-more")).forEach((b) => (b.onclick = () => taskMenuAction(b.dataset.tp, t)));
  renderBrief(t);
  renderMembers();
  updateTaskLinks();
}

function renderBrief(t) {
  const first = (t.description || "").split("\n").find((l) => l.trim()) || "";
  const acc = t.acceptance || [], passed = acc.filter((a) => a.state === "pass").length;
  const outcome = acc.length ? `<span class="tp-out">${ic("check")}${passed}/${acc.length} outcomes</span>` : "";
  const stamp = t.summary && t.summary_at ? String(t.summary_at) : "";
  const clock = stamp.startsWith(new Date().toLocaleDateString("sv-SE")) ? stamp.slice(11, 16) : stamp;
  const receipt = stamp ? `<span class="tp-out tp-receipt" title="${esc(stamp)}">${ic("check")}Status saved ${esc(clock)}</span>` : "";
  if (!first && !acc.length && !stamp) { $("#tp-brief").innerHTML = ""; return; }
  $("#tp-brief").innerHTML = TP.briefOpen
    ? `<div class="tp-brief-full"><div class="md">${md(t.description || "", taskFileDir(t))}</div>
        ${acc.length ? `<ol class="tp-acc">${acc.map((a) => `<li class="${esc(a.state)}">${esc(a.text)}</li>`).join("")}</ol>` : ""}
        ${stamp ? `<div class="tp-summary">${receipt}<p>${esc(t.summary)}</p></div>` : ""}
        <button class="btn ghost xs" id="tp-brief-toggle">Show less</button></div>`
    : `<button class="tp-brief-line" id="tp-brief-toggle"><span class="txt">${esc(first.replace(/^#+\s*/, ""))}</span>${receipt}${outcome}</button>`;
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
function setPageMembers(members) {
  const previous = currentTarget(), priorLead = tpLead()?.id;
  TP.members = members;
  renderIsolationBar($("#tp-isolation"), members.filter(m => m.isolation_id));
  // TP.target is the next default. A draft's bound recipient always takes precedence.
  const lead = tpLead()?.id;
  if (lead !== priorLead) TP.target = lead || LS.get("aihub.tp-target:" + TP.id, "");
  // Do not redirect a draft to the next idle agent when its recipient goes offline.
  else if (!TP.target && previous && members.some(m => m.id === previous.id && !tpUsable(m))) TP.target = previous.id;
  for (const [id, page] of TP.pages) {
    // Keep the transcript across a verified resume, never across New session.
    if (!tpReaderMember(page.taskNode, page.taskSession, id)) TP.pages.delete(id);
  }
}
function taskRoleField(prefix, role = "") {
  return `<label class="tp-field"><span>Role <small>· optional</small></span>
    <input id="${prefix}-role" maxlength="32" value="${esc(role)}"
      placeholder="Custom role" autocapitalize="off" autocomplete="off" spellcheck="false">
    <small>Describes the work. Use Set as lead to route messages.</small></label>`;
}

function renderMembers() {
  const box = $("#tp-members");
  if (!box) return;
  const dot = (m) => `<span class="tp-dot ${tpBusy(m) ? "busy" : tpUsable(m) ? "ok" : "off"}"></span>`;
  box.innerHTML = TP.members.map((m) => `<details class="more-menu tp-member${m.lead ? " lead" : ""}" data-member="${esc(m.id)}">
      <summary title="${esc(m.handle)}${m.role ? " · " + esc(m.role) : ""}${m.lead ? " · Lead" : ""} · ${esc(agentInfo(m).label)} on ${esc(m.node)}${m.model ? " · " + esc(modelLabel(m.model)) : ""} · ${esc(m.state)}">
        ${taskAgentAvatar(m, "sm")}${dot(m)}</summary>
      <div class="more-items tp-member-card"></div></details>`).join("")
    + `<button class="icon-btn tp-add" id="tp-add" title="Add an agent to this task" aria-label="Add an agent">${ic("plus")}</button>`;
  $("#tp-add").onclick = () => openAddMember();
  $$(".tp-member", box).forEach((el) => el.addEventListener("toggle", () => {
    if (el.open) fillMemberCard(el, TP.members.find((m) => m.id === el.dataset.member));
  }));
}

// Keep an open member card's action in sync without overwriting any edited fields.
const memberReloads = new WeakMap();
function supportsMcpReload(m) {
  return m?.kind === "tmux" && m.readable === true && ["codex", "agy"].includes(m.agent)
    && state.nodes.some(n => n.name === m.node && n.cli_reload_mcp === true);
}
function supportsCommandRequests(m) {
  return m?.agent === "codex" && m.kind === "tmux" && m.readable === true && !m.isolation_id
    && m.command_requests !== true && tpUsable(m) && state.nodes.some(n => n.name === m.node && n.codex_command_requests === true);
}
function fillMemberCard(el, m) {
  if (!m) return;
  const card = $(".tp-member-card", el);
  const machine = state.nodes.find(n => n.name === m.node);
  const preset = m.preset || Object.entries(machine?.agent_options || {}).find(([, o]) => o.agent === m.agent)?.[0]
    || machine?.presets?.find(name => name === m.agent);
  const configurable = !m.isolation_id && tpUsable(m) && CLI_CHATS.has(m.agent) && m.kind === "tmux" && m.readable !== false
    && (nodeOptions(m.node, preset) || (machine?.model_refresh === true && preset));
  card.innerHTML = `<div class="tp-card-head">${taskAgentAvatar(m, "sm")}<div><b>${esc(m.handle)}</b> <span class="tag" data-lead>Lead</span>
      <small class="muted" data-member-status></small></div></div>
    <label class="tp-field"><span>Name</span><input id="tpm-name" value="${esc(m.label)}" maxlength="48"></label>
    ${taskRoleField("tpm", m.role)}
    ${configurable ? `<div class="tp-row" id="tpm-opts"></div>
      <small class="muted">Changing these restarts the session and continues the same conversation.</small>` : ""}
    <div class="tp-card-actions"><button type="button" class="btn primary xs" id="tpm-save">Save</button><span class="grow"></span></div>
    <hr>
    <button type="button" id="tpm-lead">${ic("flag")}<span><b></b><small></small></span></button>
    <a href="${sessHash(m.node, m.session, TP.id, m.id)}">${ic("terminal")}Open its own chat &amp; terminal</a>
    <button type="button" id="tpm-resume" class="hidden">${ic("restore")}Resume chat</button>
    ${supportsMcpReload(m) ? `<button type="button" id="tpm-reload" disabled>${ic("tool")}Reload MCP</button>` : ""}
    ${supportsCommandRequests(m) ? `<button type="button" id="tpm-commands" disabled>${ic("terminal")}Enable command requests</button>` : ""}
    ${m.kind === "tmux" && !m.isolation_id ? `<button type="button" id="tpm-new">${ic("restore")}New session${m.previous ? ` <small class="muted">(${m.previous} earlier)</small>` : ""}</button>` : ""}
    <button type="button" class="danger" id="tpm-remove">${ic("x")}Remove from task</button>`;
  let edited = false;
  if (configurable) {
    const row = $("#tpm-opts", card);
    fillSessionOptions(row, "tpm", m.node, preset, m);
    row.onchange = () => { edited = true; }; // A catalog refresh alone must never restart the session.
  }
  hydrateIcons(card);
  card.onclick = (e) => e.stopPropagation();
  const changes = () => {
    const body = {};
    const name = $("#tpm-name", card).value.trim();
    if (name !== m.label) body.label = name;
    const role = $("#tpm-role", card).value.trim();
    if (role !== (m.role || "")) Object.assign(body, {role, session:m.session});
    if (edited) {
      const model = $("#tpm-model", card)?.value || "", effort = $("#tpm-effort", card)?.value || "";
      const speed = fastOption($("#tpm-opts", card));
      if (model !== (m.model || "") || effort !== (m.effort || "") ||
          ("fast" in speed && speed.fast !== (m.fast ?? null))) Object.assign(body, { model, effort, ...speed });
    }
    return body;
  };
  const reload = $("#tpm-reload", card), save = $("#tpm-save", card), resume = $("#tpm-resume", card);
  const commands = $("#tpm-commands", card);
  const lead = $("#tpm-lead", card);
  const sync = () => {
    const live = TP.members.find(row => row.id === m.id && taskMemberContinues(row, m.node, m.session));
    const link = $("a", card);
    const online = live && tpUsable(live);
    link.classList.toggle("hidden", !online);
    if (online) link.href = sessHash(live.node, live.session, TP.id, live.id);
    else link.removeAttribute("href");
    resume.classList.toggle("hidden", !!m.isolation_id || live?.resume_available !== true || !!online);
    const dirty = Object.keys(changes()).length > 0;
    const isLead = !!live?.lead;
    $("[data-lead]", card).classList.toggle("hidden", !isLead);
    lead.classList.toggle("hidden", !isLead && !live?.can_lead);
    lead.disabled = save.disabled || dirty || !(isLead || live?.can_lead);
    const action = isLead ? "Remove lead" : "Set as lead";
    lead.setAttribute("aria-label", action);
    $("b", lead).textContent = action;
    $("small", lead).textContent = dirty ? "Save or discard your changes first."
      : isLead ? "Use the last recipient by default" : "Receive new messages and delegate work";
    resume.disabled = save.disabled || live?.delivery?.state === "pending" || TP.sending || dirty;
    if (commands) {
      const eligible = supportsCommandRequests(live) && live.session === m.session;
      const draft = !!TP.draft?.text || TP.files.length > 0;
      const busy = live?.state !== "idle" || !!live.delivery || TP.sending;
      commands.classList.toggle("hidden", !eligible);
      commands.disabled = !eligible || save.disabled || dirty || draft || busy;
      commands.title = dirty ? "Save or discard your changes first." : draft ? "Send or clear your draft first."
        : busy ? "Wait until this agent is idle and delivery is confirmed." : "Restart Codex to allow command approval prompts.";
    }
    const fast = typeof live?.fast_active === "boolean" ? (live.fast_active ? " · Fast on" : " · Fast off") : "";
    $("[data-member-status]", card).textContent =
      `${m.isolation_id ? "Isolated · " : ""}${agentInfo(m).label} on ${m.node} · ${tpSaved(live) ? "Read only" : live?.state || "unavailable"}${fast}`;
    if (!reload) return;
    // Setup checks the node's saved configuration. Only an older terminal that missed it needs a restart.
    if (!online || !supportsMcpReload(live) || live.mcp_reload_needed !== true) {
      reload.disabled = true;
      reload.remove();
      return;
    }
    if (!reload.isConnected) $("#tpm-new", card).before(reload);
    const blocked = live.state !== "idle" || live.delivery?.state === "pending" || TP.sending;
    reload.disabled = save.disabled || blocked || dirty;
    reload.title = dirty ? "Save or discard your changes first." : blocked ? "Wait until this agent is idle."
      : m.agent === "codex" ? "Refresh MCP tools in the current Codex chat."
      : "Restart the idle CLI and resume this chat to load MCP tools. Save any unsent terminal input first.";
  };
  memberReloads.set(el, sync);
  card.oninput = card.onchange = sync;
  sync();
  lead.onclick = async () => {
    sync();
    if (lead.disabled || !card.isConnected) return;
    const participant = tpLead()?.id === m.id ? "" : m.id;
    lead.disabled = save.disabled = true;
    const result = await memberRequest("POST", "/lead", {participant});
    if (result) toast(participant ? `${m.handle} is the task lead` : "Task lead removed");
    else if (card.isConnected) { save.disabled = false; sync(); }
  };
  resume.onclick = async () => {
    sync();
    if (resume.disabled || resume.classList.contains("hidden")) return;
    resume.disabled = save.disabled = true;
    resume.textContent = "Resuming…";
    const result = await memberRequest("POST", `/chats/${encodeURIComponent(m.id)}/resume`, {});
    if (result) toast(`Resumed ${m.handle}`);
    el.open = false;
  };
  if (reload) reload.onclick = async () => {
    sync();
    const inPlace = m.agent === "codex" && state.nodes.some(n => n.name === m.node && n.codex_refresh_in_place);
    const detail = inPlace
      ? "AIHub will refresh MCP in place and leave this chat open. Codex may also refresh MCP for other open chats on their next turn."
      : "This restarts the idle CLI and resumes the same chat. Save any unsent terminal input before continuing.";
    if (reload.disabled || !confirm(`Reload MCP tools for ${m.handle}?\n\n${detail}`)) return;
    reload.disabled = save.disabled = true;
    reload.textContent = "Reloading MCP…";
    const result = await memberRequest("PATCH", `/chats/${encodeURIComponent(m.id)}`, { reload_mcp: true });
    if (result) toast(inPlace ? `Verified MCP tools for ${m.handle}` : `Resumed ${m.handle} to reload MCP tools`);
    el.open = false;
  };
  if (commands) commands.onclick = async () => {
    sync();
    if (commands.disabled || !card.isConnected || !confirm(`Enable command requests for ${m.handle}?\n\n` +
      "AIHub will restart this terminal and resume the same Codex chat. Codex can then request permission to run commands " +
      "such as Docker outside the sandbox. Review and approve each request yourself. This does not approve any command automatically.")) return;
    save.disabled = true;
    sync();
    commands.textContent = "Restarting Codex…";
    const result = await memberRequest("PATCH", `/chats/${encodeURIComponent(m.id)}`, {command_requests: true});
    if (result) toast(`Command requests enabled for ${m.handle}`);
    el.open = false;
  };
  save.onclick = async () => {
    const body = changes();
    if (!Object.keys(body).length) { el.open = false; return; }
    save.disabled = true;
    sync();
    if (body.model !== undefined) toast(`Restarting ${m.handle} with the new settings…`);
    if (await memberRequest("PATCH", `/chats/${encodeURIComponent(m.id)}`, body)) el.open = false;
    else if (card.isConnected) { save.disabled = false; sync(); }
  };
  $("#tpm-remove", card).onclick = async () => {
    const warning = m.isolation_id ? " This revokes file access and closes pending reviews." : "";
    if (!confirm(`Remove ${m.handle} from ${TP.id}? Its session keeps running.${warning}`)) return;
    el.open = false;
    await memberRequest("DELETE", `/chats/${encodeURIComponent(m.id)}`, {});
  };
  const fresh = $("#tpm-new", card);
  if (fresh) fresh.onclick = () => { el.open = false; openAddMember(m); };
}

async function memberRequest(method, path, body) {
  const id = TP.id;
  try {
    const result = await send(method, `/api/tasks/${encodeURIComponent(id)}${path}`, body);
    if (id !== TP.id) return;
    if (result?.participants) {
      setPageMembers(result.participants);
      renderMembers(); renderTimeline(); renderComposer();
      pollTaskPage();
    }
    return result;
  } catch (e) { toast(e.message, true); return null; }
}

// A newly launched CLI may need a decision before it has a conversation to link.
// Render only actions identified by the server. Never infer trust from terminal text.
function mountLaunchPrompts(tid = TP.id, slot = $("#tp-launch-slot")) {
  const list = document.createElement("section");
  const path = `/api/tasks/${encodeURIComponent(tid)}/launch-prompts`;
  list.id = "tp-launch-prompts";
  list.setAttribute("aria-label", "Agent startup");
  list.setAttribute("aria-live", "polite");
  slot.append(list);
  let enabled = true, trusted = "", settingsBox, release, serial = 0, applied = 0;
  const current = () => slot.isConnected;
  const pending = new Set();

  function renderSettings() {
    if (!settingsBox?.isConnected || settingsBox.dataset.folder === trusted) return;
    settingsBox.dataset.folder = trusted;
    settingsBox.classList.toggle("hidden", !trusted);
    settingsBox.innerHTML = trusted ? `<b>AIHub trusts this project folder</b>
      <code dir="auto">${esc(trusted)}</code>
      <span>Forgetting it here won’t reset trust saved by individual CLIs.</span>
      <button type="button" class="btn ghost xs" data-launch="forget">Forget folder trust</button>
      <div role="alert"></div>` : "";
    if (trusted) {
      const box = settingsBox, folder = trusted, forget = $("button", box);
      forget.disabled = pending.has("project");
      forget.onclick = () => respond(box, "project", {action:"forget", folder});
    }
  }

  function cardFor(p) {
    const trust = p.kind === "trust", remember = trust && p.remember === true;
    const card = document.createElement("article");
    card.className = "tp-launch-card";
    const screen = `<pre class="tp-ask-preview" tabindex="0">${esc(p.screen || "")}</pre>`;
    card.innerHTML = `<div class="tp-ask-head">${avatar(p, "xs")}
        <strong>${esc(agentInfo(p).label)} · ${esc(p.session)}</strong>
        <a href="${sessHash(p.node, p.session)}?tab=screen" target="_blank" rel="noopener noreferrer">${ic("terminal")} Terminal</a>
      </div>
      <b>${trust ? "Trust this folder?" : "Open Terminal to continue startup"}</b>
      <code dir="auto">${esc(p.folder)}</code>
      ${trust ? `<details><summary>View original prompt</summary>${screen}</details>
        <div class="tp-launch-actions">
          <button type="button" class="btn primary sm" data-launch="trust">Trust folder</button>
          ${remember ? '<button type="button" class="btn ghost sm" data-launch="remember">Trust this project for future agents</button>' : ""}
        </div>
        ${remember ? "<small>The CLI may save your choice. AIHub can remember this exact project root for all local CLIs. Other permissions stay unchanged.</small>" : ""}`
        : screen}
      <div role="alert"></div>`;
    for (const button of $$("button", card)) {
      button.disabled = pending.has(p.id);
      button.onclick = () => respond(card, p.id, {action:button.dataset.launch});
    }
    return card;
  }

  // A slow roster fetch must not restore an already answered prompt or forgotten trust.
  function receive() {
    const stamp = ++serial;
    return data => {
      if (!current() || stamp < applied) return;
      applied = stamp;
      enabled = Array.isArray(data?.launch_prompts);
      trusted = data.trusted_folder || "";
      renderSettings();
      const old = new Map(Array.from(list.children, el => [el.dataset.id, el]));
      for (const p of enabled ? data.launch_prompts : []) {
        const prior = old.get(p.id), sig = JSON.stringify(p);
        old.delete(p.id);
        if (prior?._signature === sig) continue;
        const card = cardFor(p);
        card.dataset.id = p.id;
        card._signature = sig;
        if (prior) prior.replaceWith(card);
        else list.append(card);
        if (list.parentElement.open && !prior) list.parentElement.scrollTop = 0;
      }
      for (const card of old.values()) card.remove();
    };
  }

  async function respond(box, id, body) {
    // The CLI can redraw its prompt while an answer is in flight.
    const row = () => id === "project" ? settingsBox : Array.from(list.children).find(el => el.dataset.id === id);
    if (!current() || !box.isConnected || row() !== box || pending.has(id)) return;
    pending.add(id);
    for (const b of $$("button", box)) b.disabled = true;
    $('[role="alert"]', box).textContent = "";
    try {
      const data = await post(`${path}/${encodeURIComponent(id)}`, body);
      receive()(data);
    } catch (e) {
      const target = row();
      const alert = target && $('[role="alert"]', target);
      if (current() && alert?.isConnected) alert.textContent = e.message;
    } finally {
      pending.delete(id);
      if (current()) {
        const target = row();
        if (target) for (const b of $$("button", target)) b.disabled = false;
        if (TP.id === tid) pollTaskPage();
      }
    }
  }

  // Add agent makes its form inert while waiting. The prompt must be a sibling
  // inside the active modal, not a descendant of that form or the inert page.
  function watch(dlg) {
    if (!dlg?.open) return;
    release?.();
    let timer;
    const done = () => {
      if (release !== done) return;
      clearTimeout(timer);
      dlg.removeEventListener("close", done);
      slot.append(list);
      release = null;
    };
    async function check() {
      if (release !== done || !current() || !dlg.open) return done();
      if (enabled) {
        const update = receive();
        try {
          const data = await api(path, {cache:"no-store"});
          if (release === done) update(data);
        }
        catch { /* Regular task polling also carries startup prompts. */ }
      }
      if (release === done) timer = setTimeout(check, 1000);
    }
    release = done;
    dlg.addEventListener("close", done);
    dlg.prepend(list);
    if (list.childElementCount) dlg.scrollTop = 0;
    timer = setTimeout(check, 500);
    return done;
  }
  return {
    receive, watch,
    settings(box) {
      settingsBox = box;
      renderSettings();
      box.closest("dialog").addEventListener("close", () => {
        if (settingsBox === box) settingsBox = null;
      }, {once:true});
    },
    dispose() { release?.(); settingsBox?.closest("dialog")?.close(); }
  };
}

/* Only Start new sends a task brief. Resume and Running both attach an existing chat. */
function openAddMember(replacing = null) {
  if (replacing?.isolation_id) return;
  const taskId = TP.id;
  const nodes = state.nodes.filter((n) => n.tmux && (n.presets || []).length);
  const candidates = (sessions) => sessions.filter((s) => s.is_agent && !s.isolation_id && s.kind === "tmux"
    && !TP.members.some((m) => m.node === s.node && m.session === s.id));
  const running = candidates(state.sessions);
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog";
  const machine = replacing?.node || nodes[0]?.name || "";
  dlg.innerHTML = `<form method="dialog">
    <h3>${replacing ? `New session for ${esc(replacing.handle)}` : "Add an agent"}</h3>
    ${replacing ? "" : `<div class="seg session-mode" role="group" aria-label="Session type">
      <button type="button" data-mode="new" aria-pressed="true" class="on">Start new</button>
      <button type="button" data-mode="resume" aria-pressed="false">Resume</button>
      <button type="button" data-mode="link" aria-pressed="false" title="Use a running chat">Running</button></div>`}
    <div class="tp-row" id="am-source"><label class="tp-field"><span>Machine</span><select id="am-node" ${replacing ? "disabled" : ""}>
        ${nodes.map((n) => `<option ${n.name === machine ? "selected" : ""}>${esc(n.name)}</option>`).join("")}</select></label>
        <label class="tp-field"><span>Agent</span><select id="am-preset"></select></label></div>
    <div id="am-trust" class="hidden"></div>
    ${taskRoleField("am", replacing?.role)}
    <div data-pane="new">
      <div class="tp-row" id="am-opts"></div>
      <div id="am-isolation" class="hidden"></div>
      ${replacing ? "" : `<label class="tp-field"><span>Name</span><input id="am-name" placeholder="e.g. Alex" maxlength="48"></label>`}
      <label class="tp-field"><span>First message <small class="muted" id="am-brief">(optional: with it the agent starts working; without it, it reads the brief and waits for you)</small></span>
        <textarea id="am-text" rows="3" placeholder="e.g. Start with the design, then ask me before writing code"></textarea></label>
    </div>
    <div data-pane="resume" id="am-history" class="hidden"></div>
    <div data-pane="link" class="hidden"><div class="tp-pick" role="radiogroup" aria-label="Running chats"></div></div>
    <p class="err" id="am-err"></p>
    <div class="tp-card-actions"><span class="grow"></span><button class="btn ghost sm" value="cancel">Cancel</button>
      <button class="btn primary sm" id="am-go" value="go">${replacing ? "Start new session" : "Add"}</button></div></form>`;
  document.body.append(dlg);
  hydrateIcons(dlg);
  let mode = "new", pickerTimer = 0, pickerRevision = 0;
  const picker = $(".tp-pick", dlg);
  const go = $("#am-go", dlg), form = $("form", dlg);
  TP.launch?.settings($("#am-trust", dlg));
  const history = historyPicker($("#am-history", dlg), go, true);
  const isolation = isolationOption($("#am-isolation", dlg), tpTask()?.project, true);
  let optionsFor = "";
  let lastRows = "";
  const selectedChat = () => $("input:enabled:checked", picker)?._session;
  const showRunning = (sessions) => {
    const checked = selectedChat();
    const rank = (s) => waitingForChat(s) ? 2 : runningTasks(s).includes(taskId) ? 0 : 1;
    sessions.sort((a,b) => rank(a) - rank(b) || (b.activity || 0) - (a.activity || 0));
    const html = sessions.map(s => {
      const waiting = waitingForChat(s);
      const task = runningTaskLabel(s);
      const sub = [s.node, runningModel(s), ago(s.activity, " ago")].filter(Boolean).join(" · ");
      const where = runningFolder(s) || s.name;
      return `<label class="tp-pick-row am-choice" title="${esc([s.name, s.cwd].filter(Boolean).join(" · "))}">
        <input type="radio" name="am-run" value="${esc(s.node)}|${esc(s.id)}" ${waiting ? "disabled" : ""}>${avatar(s, "sm")}
        <span class="am-info"><span class="am-head"><b>${esc(runningName(s))}</b><small>${esc(STATE_LABEL[s.state] || "Unknown")}</small></span>
        ${task ? `<span class="am-task">${esc(task)}</span>` : ""}
        <small class="muted">${esc(sub)}</small>${where ? `<small class="muted">${esc(where)}</small>` : ""}
        ${waiting ? "<small>No verified chat yet · Cannot link</small>" : ""}</span></label>`;
    }).join("") || '<span class="muted small">No other running chats.</span>';
    const signature = JSON.stringify([html, sessions.map(s => s.transcript)]);
    if (lastRows !== signature) {
      const focus = picker.contains(document.activeElement);
      lastRows = signature;
      picker.innerHTML = html;
      hydrateIcons(picker);
      $$("input", picker).forEach((el, i) => el._session = sessions[i]);
      const selected = checked && $$("input:enabled", picker).find(el =>
        sameS(el._session, checked) && el._session.transcript === checked.transcript);
      if (selected) {
        selected.checked = true;
        if (focus) selected.focus({preventScroll:true});
      }
    }
  };
  const reloadRunning = async (revision) => {
    if (!dlg.open || revision !== pickerRevision) return;
    try {
      const sessions = await api("/api/sessions");
      if (dlg.open && revision === pickerRevision) showRunning(candidates(sessions));
    } catch (e) {
      if (dlg.open && revision === pickerRevision) $("#am-err", dlg).textContent = e.message;
    }
    if (dlg.open && revision === pickerRevision) pickerTimer = setTimeout(() => reloadRunning(revision), TP_POLL_MS);
  };
  const fillPresets = () => {
    const n = nodes.find((x) => x.name === $("#am-node", dlg).value);
    const presets = n?.presets || [];
    const want = replacing?.preset || n?.default_preset || presets.find((p) => p === "claude") || presets[0];
    $("#am-preset", dlg).innerHTML = presets.map((p) => `<option value="${esc(p)}" ${p === want ? "selected" : ""}>${esc(AGENTS[p]?.label || p)}</option>`).join("");
    if (replacing) $("#am-preset", dlg).disabled = Boolean(replacing.preset);
    fillOpts();
  };
  const fillOpts = (current = replacing || {}) => {
    const node = $("#am-node", dlg).value, preset = $("#am-preset", dlg).value;
    isolation.configure(node, preset, !replacing && mode === "new");
    if (mode === "resume") return history.start(node, preset);
    const key = JSON.stringify([node, preset]);
    fillSessionOptions($("#am-opts", dlg), "am", node, preset, optionsFor === key ? current : current || {});
    optionsFor = key;
  };
  $("#am-node", dlg).onchange = fillPresets;
  $("#am-preset", dlg).onchange = () => fillOpts();
  fillPresets();
  $$("[data-mode]", dlg).forEach((b) => (b.onclick = () => {
    if (mode === b.dataset.mode) return;
    mode = b.dataset.mode;
    $("#am-err", dlg).textContent = "";
    clearTimeout(pickerTimer);
    ++pickerRevision;
    history.stop();
    modelMenus.delete($("#am-opts", dlg));
    go.textContent = "Add";
    go.disabled = false;
    $("#am-source", dlg).classList.toggle("hidden", mode === "link");
    $$("[data-mode]", dlg).forEach(x => {
      x.classList.toggle("on", x === b);
      x.setAttribute("aria-pressed", String(x === b));
    });
    $$("[data-pane]", dlg).forEach(p => p.classList.toggle("hidden", p.dataset.pane !== mode));
    if (mode === "link") {
      if (!picker.childElementCount) showRunning(running);
      reloadRunning(pickerRevision);
    } else fillOpts(null);
  }));
  dlg.oncancel = e => { if (form.inert) e.preventDefault(); };
  dlg.onclose = () => { clearTimeout(pickerTimer); history.stop(); dlg.remove(); };
  go.onclick = async (e) => {
    e.preventDefault();
    if (taskId !== TP.id) { dlg.close(); return; }
    if (form.inert || go.disabled) return;
    form.inert = true;
    go.disabled = true; $("#am-err", dlg).textContent = "";
    const release = mode !== "link" && TP.launch?.watch(dlg);
    try {
      let result;
      const role = $("#am-role", dlg).value.trim();
      const roleOption = role || replacing?.role ? {role} : {};
      if (mode === "resume") {
        const chat = history.selection();
        if (!chat) throw new Error("Choose a conversation.");
        history.stop();
        go.textContent = chat.running ? "Adding…" : "Resuming…";
        const session = await resumeExisting(chat);
        if (taskId !== TP.id || !dlg.open) { dlg.close(); return; }
        result = await post(`/api/tasks/${encodeURIComponent(taskId)}/chats`, {
          node: session.node, session: session.id, conversation: chat.conversation, ...roleOption });
      } else if (mode === "link") {
        const pick = selectedChat();
        if (!pick) throw new Error("Choose a running chat.");
        const {node, id: session} = pick;
        result = await post(`/api/tasks/${encodeURIComponent(taskId)}/chats`, { node, session, ...roleOption });
      } else {
        go.textContent = "Starting…";
        result = await post(`/api/tasks/${encodeURIComponent(TP.id)}/members`, {
          node: $("#am-node", dlg).value, preset: $("#am-preset", dlg).value,
          ...(isolation.checked() ? {isolated: true} : {}),
          model: $("#am-model", dlg)?.value || "", effort: $("#am-effort", dlg)?.value || "", ...fastOption($("#am-opts", dlg)),
          ...roleOption, name: $("#am-name", dlg)?.value || "", text: $("#am-text", dlg).value, replace: replacing?.id || "" });
      }
      if (taskId !== TP.id) { dlg.close(); return; }
      if (result.participants) setPageMembers(result.participants);
      if (result.participant && !tpLead() && !TP.draft.recipient) setTarget(result.participant.id);
      renderMembers(); renderTimeline(); renderComposer(); dlg.close(); pollTaskPage();
    } catch (err) {
      $("#am-err", dlg).textContent = err.message;
      go.disabled = false; go.textContent = replacing ? "Start new session" : "Add";
      if (mode === "resume") history.sync();
    } finally { if (release) release(); form.inert = false; }
  };
  dlg.showModal();
}

/* ---------- linked Codex history (read-only, separate from live members) ---------- */
function updateTaskLinks(items = TP.links) {
  const button = $("#tp-links");
  if (!button) return;
  button.classList.toggle("hidden", !state.nodes.some((n) => n.codex_history));
  const changed = TP.onLinks && JSON.stringify(items) !== JSON.stringify(TP.links);
  TP.links = items;
  $("#tp-link-count").textContent = items.length;
  button.classList.toggle("soft", !!items.length);
  button.classList.toggle("ghost", !items.length);
  button.setAttribute("aria-label", `Linked chats (${items.length})`);
  TP.onLinks?.(changed);
}

function openTaskLinks() {
  const tid = TP.id, path = `/api/tasks/${encodeURIComponent(tid)}/linked-chats`;
  const dlg = document.createElement("dialog");
  dlg.id = "tp-link-dialog";
  dlg.className = "tp-dialog";
  dlg.setAttribute("aria-labelledby", "tl-heading");
  dlg.innerHTML = `<div class="tp-card-actions"><h3 class="grow" id="tl-heading">Linked chats</h3>
      <button class="icon-btn sm" id="tl-close" aria-label="Close">${ic("x")}</button></div>
    <div id="tl-picker">
      <section id="tl-members" aria-label="Task conversations"></section>
      <b class="small">Linked references</b>
      <div id="tl-scope" class="small muted"></div>
      <form role="search">
        <div class="tp-card-actions">
          <label class="tp-field"><input type="search" autofocus id="tl-query" placeholder="Search local Codex chats" aria-label="Search by title or ID"></label>
          <button class="btn primary sm">${ic("search")} Search</button>
        </div>
        <label class="small muted"><input type="checkbox" id="tl-content"> Also search message text</label>
      </form>
      <div id="tl-list"></div>
    </div>
    <div id="tl-reader" class="hidden">
      <div class="tp-card-actions"><button class="btn ghost xs" id="tl-back">${ic("back")} Back to chats</button>
        <span id="tl-info" class="small muted"></span></div>
      <div id="tl-transcript" tabindex="0"></div>
    </div>
    <div id="tl-status" role="status" class="small muted"></div>`;
  document.body.append(dlg);
  const find = (s) => $(s, dlg);
  const query = find("#tl-query"), list = find("#tl-list"), status = find("#tl-status");
  const transcript = find("#tl-transcript"), form = find("form");
  const members = find("#tl-members"), lifetime = new AbortController();
  let available = null, results = null, linkedOnly = false, preview = null, busy = false;
  let pending = null, lastBrowse = 0, lastDraw = 0;
  const active = () => dlg.open && TP.id === tid;
  const linked = (id) => TP.links.find((x) => x.id === id);
  const memberPage = (m) => {
    const page = TP.pages.get(m.id);
    return page && taskMemberContinues(m, page.taskNode, page.taskSession) ? page : null;
  };
  const lastMessage = (page) => {
    const last = page?.messages?.findLast(m => m.ts && (m.role === "user" || m.role === "assistant"));
    return taskTimelineTime(last?.ts) / 1000;
  };
  const updated = (item) => item.updated || item.mtime || 0;
  const age = (ts) => ts ? "Updated " + ago(ts, " ago") : "";
  const memberStatus = (m) => [agentInfo(m).label + (m.kind === "tmux" ? " CLI" : ""), tpSaved(m) ? "Disconnected · Read only" : TASK_GROUP_STATE[m.state] || m.state,
    age(lastMessage(memberPage(m)))].filter(Boolean).join(" · ");
  const readable = (m) => tpSaved(m) || (m && m.readable && tpUsable(m));
  const rendered = new Map();
  // Rows can move as a chat becomes active. Keep the reader's place and keyboard focus on the same chat.
  function rows(box, html) {
    if (rendered.get(box) === html) return;
    rendered.set(box, html);
    const focus = box.contains(document.activeElement) ? document.activeElement : null;
    const top = box.getBoundingClientRect().top;
    const anchor = box.scrollTop && $$("[data-id]", box).find(el => el.getBoundingClientRect().bottom > top);
    const offset = anchor && anchor.getBoundingClientRect().top;
    const byId = el => el && $(`[data-id="${CSS.escape(el.dataset.id)}"]`, box);
    box.innerHTML = html;
    const match = byId(anchor);
    if (match) box.scrollTop += match.getBoundingClientRect().top - offset;
    if (focus) {
      const old = focus.closest("[data-id]"), target = old ? byId(old) : box;
      const name = focus.getAttributeNames().find(k => k.startsWith("data-"));
      (target?.querySelector(`[${name}]`) || target?.querySelector("button") || query).focus({preventScroll:true});
    }
  }
  function drawMembers() {
    members.classList.toggle("hidden", !!results || !!query.value.trim() || !TP.members.length);
    rows(members, '<b class="small">Task conversations</b>' + TP.members.map(m =>
      `<div class="tl-item" data-id="${esc(m.id)}"><div class="grow"><b>${esc(m.handle)}</b>
        <div class="small muted">${esc(memberStatus(m))}</div></div>
        <button class="btn ghost sm" data-member-view ${readable(m) ? "" : "disabled"}>View</button></div>`).join(""));
  }
  function draw() {
    lastDraw = Date.now();
    drawMembers();
    const source = results ?? (linkedOnly ? TP.links : available);
    const items = source?.map(item => ({...item, ...linked(item.id)}));
    if (!results) items?.sort((a, b) => updated(b) - updated(a));
    const heading = results ? "Search results" : linkedOnly ? "Linked to " + esc(tid) : "All chats";
    const empty = results ? "No matches. Try another title or include message text."
      : linkedOnly ? "No chats linked to this task yet." : "No local Codex chats found.";
    const toggle = results || linkedOnly ? "Show all" : "Show linked (" + TP.links.length + ")";
    const header = `<div class="tp-card-actions"><b class="small grow">${heading}${items ? " (" + items.length + ")" : ""}</b>
      <button class="btn ghost xs" data-linked-only>${toggle}</button></div>`;
    if (!items) {
      rows(list, header + '<div class="tl-empty small muted">Loading chats…</div>');
      return;
    }
    rows(list, header +
      (items.map((item) => {
        const meta = [item.source === "desktop" ? "Codex Desktop" : "Codex CLI",
          item.unavailable ? "Unavailable" : age(updated(item))].filter(Boolean);
        const title = item.id + (item.linked_at ? "\nLinked " + new Date(item.linked_at * 1000).toLocaleString() : "");
        return `<div class="tl-item" data-id="${esc(item.id)}">
          <div class="grow"><b>${esc(item.title || item.id)}</b>
            <div class="small muted" title="${esc(title)}">${esc(meta.join(" · "))}</div>
            ${item.snippet ? `<div class="tl-snippet">${esc(item.snippet)}</div>` : ""}</div>
          <div class="tp-card-actions">${linked(item.id)
            ? `<button class="btn ghost sm" data-view ${item.unavailable ? "disabled" : ""}>View</button><button class="btn danger-t xs" data-unlink>Unlink</button>`
            : '<button class="btn soft sm" data-link>Link</button>'}</div></div>`;
      }).join("") || `<div class="tl-empty small muted">${empty}</div>`));
  }
  function current(reader) {
    const m = reader.member;
    if (m) {
      const live = tpReaderMember(m.node, m.session, m.id);
      if (!readable(live) && !(live?.readable && (live.state === "starting" || pendingTaskRestart(live)))) return null;
      reader.member = live;
      return live;
    }
    const ref = linked(reader.id);
    return ref && !ref.unavailable ? ref : null;
  }
  function cancelRefresh() {
    pending?.abort();
    pending = null;
  }
  function back() {
    cancelRefresh();
    preview = null;
    find("#tl-picker").classList.remove("hidden");
    find("#tl-reader").classList.add("hidden");
    find("#tl-heading").textContent = "Linked chats";
    transcript.replaceChildren();
    status.textContent = "";
    draw();
    query.focus({preventScroll:true});
  }
  async function background(action) {
    if (busy || pending || document.hidden || !active()) return;
    const request = pending = new AbortController();
    try {
      await action(request.signal);
      if (pending === request && status.dataset.retry) {
        status.textContent = "";
        delete status.dataset.retry;
      }
    } catch (e) {
      if (pending !== request || !active()) return;
      status.className = "small muted";
      status.textContent = "Could not refresh chats. Retrying…";
      status.dataset.retry = "1";
    } finally {
      if (pending === request) pending = null;
    }
  }
  // The task already polls its roster and scoped session pages. Reuse both, and read an original thread
  // only while the user is viewing it and its revision changes. Never replay a message-body search.
  function sync(changed, pagesReady = false) {
    if (tid !== TP.id) return;
    find("#tl-scope").textContent = "Read-only references update automatically when the original Codex thread changes. New task replies appear in Task conversations."
      + (tpTask()?.context_sharing === "off" ? " Sharing with task agents is off." : "");
    const r = preview;
    if (!r) {
      if (changed || Date.now() - lastDraw > 30000) draw();
      else if (pagesReady) drawMembers();
      if (!results && !linkedOnly && Date.now() - lastBrowse > 8000) background(loadAll);
      return;
    }
    const item = current(r);
    if (!item) return back();
    if (busy || document.hidden) return;
    if (r.member) {
      const page = pagesReady && memberPage(item);
      if (page && page !== r.page) showPage(r, page);
    } else {
      find("#tl-info").textContent = ["Linked reference", age(updated(item))].filter(Boolean).join(" · ");
      if (r.revision && (item.revision || updated(item)) === r.revision && item.lineage === r.page.lineage) return;
      background(async signal => {
        const page = await read(r, signal);
        // A tab can sleep through more than one page. Bridge short gaps without dropping loaded history.
        for (let n = 0; page.lineage === r.page.lineage && page.first > r.total && n < 3 && !signal.aborted; n++) {
          const prior = await read(r, signal, page.first);
          if (prior.first >= page.first || prior.revision !== page.revision || prior.lineage !== page.lineage) break;
          page.messages.unshift(...prior.messages);
          page.first = prior.first;
        }
        if (!signal.aborted && preview === r && current(r)) showPage(r, page);
      });
    }
  }
  async function run(action) {
    if (busy) return;
    cancelRefresh();
    busy = true;
    find("#tl-picker").inert = find("#tl-reader").inert = true;
    status.className = "small muted";
    delete status.dataset.retry;
    status.textContent = "Loading…";
    try {
      await action();
      status.textContent = "";
    } catch (e) {
      status.className = "err";
      status.textContent = e.message;
    } finally {
      busy = false;
      find("#tl-picker").inert = find("#tl-reader").inert = false;
      if (active() && preview) transcript.focus({preventScroll:true});
    }
  }
  function read(r, signal, before) {
    const params = (r.member ? "limit=80" : "limit=30") + (before ? "&before=" + encodeURIComponent(before) : "");
    return api(r.member ? tpReadUrl(r.member, params)
      : `${path}/${encodeURIComponent(r.id)}?${params}`, {signal, cache:"no-store"});
  }
  function showPage(r, page, earlier = false) {
    const item = current(r);
    if (!item || !Array.isArray(page.messages)) return;
    const follow = !earlier && transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 32;
    const oldHeight = transcript.scrollHeight, oldTop = transcript.scrollTop;
    // Keep previously loaded history on overlap. Discard stale offsets after a log replacement or a gap.
    const replaced = !r.member && page.lineage !== r.page?.lineage;
    if (!earlier && (replaced || r.total == null || page.total < r.total || page.first > r.total)) {
      transcript.replaceChildren();
      r.first = page.first;
    }
    if (!earlier) {
      r.page = page;
      r.total = page.total;
      r.revision = page.revision || updated(page);
      find("#tl-heading").textContent = r.member ? item.handle : page.title || item.title || r.id;
      find("#tl-info").textContent = r.member ? "Task conversation · " + memberStatus(item)
        : ["Linked reference", age(updated(page))].filter(Boolean).join(" · ");
    }
    r.first = Math.min(page.first, r.first);
    find("#tl-transcript .tl-empty")?.remove();
    const before = find(".tl-message");
    const firstTop = before?.getBoundingClientRect().top;
    const dir = r.member ? chatFileDir(page.session || taskMemberSession(item), tpTask(), item.node) : page.workspace_dir;
    page.messages.forEach((m, i) => {
      if ((m.role !== "user" && m.role !== "assistant") || !m.text) return;
      const index = page.first + i;
      const text = r.member && m.role === "user" ? tpUserText(m.text) : m.text;
      const role = m.role === "user" ? (r.member && tpRelayLabel(m.text)) || "You" : r.member ? item.handle : "Codex";
      const existing = find(`.tl-message[data-index="${index}"]`);
      // The Markdown renderer escapes markup and never loads remote images.
      if (existing) {
        existing.firstChild.textContent = role;
        if (existing._source !== text || existing._directory !== dir) {
          existing.lastChild.innerHTML = md(text, dir);
          existing._source = text;
          existing._directory = dir;
        }
        return;
      }
      const row = document.createElement("div");
      row.className = "tl-message";
      row.dataset.index = index;
      row._source = text;
      row._directory = dir;
      row.innerHTML = `<b class="small muted">${esc(role)}</b><div class="md">${md(text, dir)}</div>`;
      transcript.insertBefore(row, earlier || (before && index < Number(before.dataset.index)) ? before : null);
    });
    if (!find(".tl-message")) transcript.insertAdjacentHTML("beforeend", '<div class="tl-empty muted">No messages to display.</div>');
    if (!r.first) find("#tl-older")?.remove();
    else if (!find("#tl-older")) {
      transcript.insertAdjacentHTML("afterbegin", '<button id="tl-older" class="btn ghost xs">Load earlier messages</button>');
      find("#tl-older").onclick = () => view(r, r.first);
    }
    const shift = before ? before.getBoundingClientRect().top - firstTop : 0;
    transcript.scrollTop = earlier ? oldTop + transcript.scrollHeight - oldHeight : follow ? transcript.scrollHeight : oldTop + shift;
  }
  function view(r, before) {
    if (!current(r)) return;
    return run(async () => {
      let page = await read(r, lifetime.signal, before);
      if (!active() || !current(r) || (before && preview !== r)) return;
      // A rollback can change the meaning of every offset while the user is loading history.
      if (before && !r.member && page.lineage !== r.page.lineage) {
        before = undefined;
        page = await read(r, lifetime.signal);
        if (!active() || !current(r) || preview !== r) return;
      }
      if (!Array.isArray(page.messages)) throw new Error("This conversation is unavailable.");
      preview = r;
      find("#tl-picker").classList.add("hidden");
      find("#tl-reader").classList.remove("hidden");
      showPage(r, page, !!before);
    });
  }
  async function loadAll(signal = lifetime.signal) {
    const initial = TP.links;
    lastBrowse = Date.now();
    const data = await api(path + "?all=1", {signal, cache:"no-store"});
    if (!active() || signal.aborted) return;
    if (!Array.isArray(data.available)) throw new Error("The local chat list is unavailable. Try Search again.");
    available = data.available;
    if (TP.links === initial) updateTaskLinks(data.items);
    if (!results && !linkedOnly && !preview) draw();
  }
  function resetList(onlyLinked = false) {
    linkedOnly = onlyLinked;
    results = null;
    status.textContent = "";
    draw();
    list.scrollTop = 0;
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    if (!query.value.trim()) {
      resetList();
      return background(loadAll);
    }
    run(async () => {
      const data = await api(path + "/search", {method:"POST", signal:lifetime.signal, headers:{"Content-Type":"application/json"},
        body:JSON.stringify({query:query.value.trim(), content:find("#tl-content").checked})});
      if (!active()) return;
      results = data.items;
      linkedOnly = false;
      draw();
      list.scrollTop = 0;
    });
  };
  form.oninput = (event) => {
    status.textContent = "";
    if (results || (linkedOnly && event.target === query)) resetList();
    else drawMembers();
  };
  members.onclick = (event) => {
    const button = event.target.closest("[data-member-view]");
    if (!button || busy) return;
    const member = TP.members.find(m => m.id === button.closest("[data-id]").dataset.id);
    if (readable(member)) view({member});
  };
  list.onclick = (event) => {
    const button = event.target.closest("button");
    if (!button || busy) return;
    if (button.hasAttribute("data-linked-only")) {
      form.reset();
      resetList(!results && !linkedOnly);
      query.focus();
      return;
    }
    const id = button.closest("[data-id]").dataset.id;
    if (button.hasAttribute("data-view")) return view({id});
    run(async () => {
      const data = button.hasAttribute("data-link")
        ? await post(path, { id }) : await send("DELETE", path + "/" + encodeURIComponent(id), {});
      if (active()) updateTaskLinks(data.items);
    });
  };
  find("#tl-back").onclick = back;
  find("#tl-close").onclick = () => dlg.close();
  dlg.onclose = () => {
    lifetime.abort();
    cancelRefresh();
    if (TP.onLinks === sync) TP.onLinks = null;
    dlg.remove();
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) cancelRefresh();
    else if (active()) sync(true, true);
  }, {signal:lifetime.signal});
  TP.onLinks = sync;
  sync(true);
  dlg.showModal();
  loadAll().catch((e) => {
    if (!active()) return;
    available = [];
    if (!busy && !results && !linkedOnly) {
      resetList(true);
      status.textContent = e.message;
    }
  });
}

/* ---------- agent questions and file reservations ---------- */
const TP_EXCHANGE_STATUS = {
  sending:"Sending question", waiting:"Waiting for reply", queued:"Reply queued", delivering:"Sending reply",
  confirming:"Checking receipt",
  delivered:"Reply delivered", blocked:"Blocked", expired:"Expired", uncertain:"Delivery unconfirmed", cancelled:"Cancelled"
};

// A submitted reply can still be waiting for the CLI to put it in the chat.
// Keep those receipts separate from replies AIHub can still cancel.
const TP_EXCHANGE_ACTIVE = new Map([
  ["confirming", n => `Checking ${n} receipt${n === 1 ? "" : "s"}`],
  ["delivering", n => `Sending ${n} ${n === 1 ? "reply" : "replies"}`],
  ["queued", n => `${n} ${n === 1 ? "reply" : "replies"} queued`],
  ["waiting", n => `Waiting for ${n} ${n === 1 ? "reply" : "replies"}`],
  ["sending", n => `Sending ${n} question${n === 1 ? "" : "s"}`],
]);

// Fetch content only when requested. Keep the review open across unrelated polls,
// and discard it (including the retry token) when its task or exchange changes.
async function tpReviewExchange(box, x, url, retry) {
  if (box._review?.open) return;
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog tp-relay-dialog";
  dlg.setAttribute("aria-labelledby", "tp-relay-heading");
  dlg._exchange = JSON.stringify(x);
  box._review = dlg;
  dlg.innerHTML = `<header><h3 id="tp-relay-heading" class="grow">Delivery details</h3>
      <button type="button" class="icon-btn sm" aria-label="Close">${ic("x")}</button></header>
    <div class="tp-relay-messages" tabindex="0"></div>
    <footer><span class="grow" role="status">Loading messages…</span></footer>`;
  document.body.append(dlg);
  $("button", dlg).onclick = () => dlg.close();
  dlg.onclose = () => {
    if (box._review === dlg) box._review = null;
    dlg.remove();
  };
  dlg.showModal();
  const status = $("[role=status]", dlg);
  try {
    const data = await api(url, {cache:"no-store"});
    if (!dlg.open || !box.isConnected) return;
    const message = (label, member, body) => body
      ? `<section><b>${label} from ${esc(member)}</b><div dir="auto">${esc(body)}</div></section>` : "";
    $(".tp-relay-messages", dlg).innerHTML = message("Question", x.from, data.question)
      + message("Reply", x.to, data.reply);
    // An uncertain question may now have a verified answer. Never replay the question
    // or treat an uncertain reply as a safe retry.
    const returnOnly = x.status === "uncertain" && x.direction === "question" && data.return_only === true;
    if ((x.status === "uncertain" && !returnOnly) || data.can_retry !== true
        || typeof data.token !== "string" || !data.token || typeof data.reply !== "string" || !data.reply.trim()) {
      status.textContent = data.reason || x.detail || "This reply is unavailable for retry.";
      return;
    }
    status.textContent = returnOnly
      ? `Gemini received the question. Only the reply will go to ${x.from}. The question won't be sent again.`
      : `Share with ${x.from} for reference. Your latest request takes priority.`;
    const send = document.createElement("button");
    send.className = "btn primary sm";
    send.type = "button";
    send.textContent = returnOnly ? "Return reply" : "Retry reply";
    send.onclick = () => {
      if (!dlg.open || !box.isConnected) return;
      dlg.close();
      retry(data.token);
    };
    $("footer", dlg).append(send);
  } catch (e) {
    if (dlg.open) status.textContent = e.message;
  }
}

/* ---------- task discussions ---------- */
// Keep these drafts separate from ordinary chat, even when a task changes mid-send.
const discussionDrafts = new Map();
const discussionSetups = new Map();
const discussionPending = new Set();
const discussionMember = m => m.node === "mac" && m.kind === "tmux" && m.readable && !m.isolation_id
  && ["codex", "claude", "agy", "gemini"].includes(m.agent) && tpUsable(m);
const discussionLive = d => ["starting", "active", "paused"].includes(d?.state);
const discussionName = (d, id) => id === "user" ? "You" : d.members.find(m => m.id === id)?.handle || "Agent";

function discussionLabel(d) {
  const state = {starting:"Starting", active:"Discussion", paused:"Paused", stopped:"Ended", finished:"Finished", blocked:"Blocked"};
  const speaker = d.state === "active" && d.speaker && discussionName(d, d.speaker);
  const label = d.finishing ? "Wrapping up" : d.phase === "waiting" ? "Your turn" : state[d.state] || d.state;
  const round = d.round && `Round ${d.round}` + (d.rounds ? " of " + d.rounds : "");
  return [label, round, speaker].filter(Boolean).join(" · ");
}

function discussionControls(root, d, pending) {
  const box = $(".td-controls", root);
  const waiting = d.phase === "waiting" && !d.rounds;
  const key = [d.state, waiting, d.finishing].join("|");
  if (box.dataset.state !== key) {
    box.dataset.state = key;
    const pause = waiting ? "" : d.state === "paused" ? '<button class="btn soft xs" data-discuss="resume">Resume</button>'
      : '<button class="btn ghost xs" data-discuss="pause">Pause</button>';
    const recap = '<button class="btn soft xs" data-discuss="summarize" title="Ask the host for a final summary">Summarize &amp; end</button>';
    const stop = '<button class="btn danger-t xs" data-discuss="stop" title="Stop scheduling turns without a summary">End now</button>';
    box.innerHTML = ["active","paused"].includes(d.state) ? (d.finishing ? "" : pause + recap) + stop : "";
  }
  for (const button of $$("button", box)) button.disabled = pending;
}

function discussionSetup(dialog, members, submit, room = null) {
  const lead = room ? members.find(m => m.lead) : tpLead(), selected = room ? null : currentTarget();
  const host = members.includes(lead) ? lead : members.includes(selected) ? selected : members[0];
  const presets = state.nodes.find(n => n.name === "mac")?.presets;
  const invites = ["codex","claude","agy"].filter(p => (!presets?.length || presets.includes(p))
    && !members.some(m => m.agent === p || p === "agy" && m.agent === "gemini"));
  dialog.innerHTML = `<form>
    <div class="td-top"><h3 id="td-title">${room ? "Set the agenda" : "Start a discussion"}</h3>
      ${room ? "" : `<a class="btn soft xs" href="#discuss/${encodeURIComponent(TP.id)}">${ic("discuss")}Roundtable</a>`}</div>
    <label class="field"><span>Topic</span>
      <textarea name="topic" rows="3" maxlength="1200" required ${room ? "" : "autofocus"} placeholder="What would you like to explore?"></textarea></label>
    <label class="field"><span>Host</span><select name="host">
      ${members.map(m => `<option value="${esc(m.id)}">${esc(m.handle)}${m.role ? " · " + esc(m.role) : ""}</option>`).join("")}
    </select></label>
    <fieldset><legend>Participants</legend>
      <div class="td-roster">${members.map(m => `<label>
        <input type="checkbox" name="member" value="${esc(m.id)}">
        ${room ? roundtableFace(m) : taskAgentAvatar(m)}<span><b>${esc(m.handle)}</b><small>${esc([m.role, agentInfo(m).label,
          m.model && modelLabel(m.model)].filter(Boolean).join(" · "))}</small></span><small class="td-host">Host</small>
      </label>`).join("")}</div>
    </fieldset>
    <label class="field${invites.length ? "" : " hidden"}"><span>Invite another agent</span>
      <select name="invite"><option value="">Use selected agents only</option>${invites.map(p =>
        `<option value="${p}">Invite ${esc(AGENTS[p].label)}</option>`).join("")}</select>
    </label>
    <div class="td-note"><span class="td-mode"></span>${room?.previous ? " Starting a discussion replaces this task’s previous transcript." : ""}</div>
    <div class="td-error" role="alert"></div>
    <menu><button type="button" class="btn ghost">${room ? room.previous ? "Back to transcript" : "Back to task" : "Cancel"}</button>
      <button type="submit" class="btn primary">Start discussion</button></menu>
  </form>`;
  const form = $("form", dialog), fields = form.elements;
  const inputs = $$('input[name="member"]', form);
  const included = () => inputs.filter(i => i.checked).map(i => i.value);
  const start = $('[type="submit"]', form);
  fields.host.value = host.id;
  if (room?.draft) {
    const saved = room.draft;
    fields.topic.value = saved.topic;
    if (members.some(m => m.id === saved.host && m.session === saved.sessions[m.id])) fields.host.value = saved.host;
    for (const input of inputs) {
      const m = members.find(m => m.id === input.value);
      input.checked = saved.members.includes(m.id) && saved.sessions[m.id] === m.session;
    }
    if (invites.includes(saved.invite)) fields.invite.value = saved.invite;
  }
  const snapshot = () => ({host:fields.host.value, topic:fields.topic.value,
    members:included(), invite:fields.invite.value, sessions:Object.fromEntries(members.map(m => [m.id,m.session]))});
  function sync() {
    for (const input of inputs) {
      const isHost = input.value === fields.host.value;
      input.disabled = isHost;
      if (isHost) input.checked = true;
      input.closest("label").classList.toggle("host", isHost);
    }
    const size = included().length + Number(!!fields.invite.value);
    $(".td-mode",form).textContent = size === 1 ? "The host waits for you after each response."
      : "Agents keep taking turns in the background until you pause or end the discussion.";
    const over = size > 6;
    start.disabled = over || !fields.topic.value.trim();
    $(".td-error", dialog).textContent = over ? "Choose up to six agents, including the host." : "";
  }
  fields.topic.oninput = form.onchange = () => { sync(); room?.onChange(snapshot()); };
  sync();
  if (room) room.onChange(snapshot());
  else $(".td-top a", form).onclick = () => discussionSetups.set(TP.id, snapshot());
  $('button[type="button"]', form).onclick = () => room ? room.cancel() : dialog.close();
  form.onsubmit = async e => {
    e.preventDefault();
    if (start.disabled) return;
    const ids = included();
    if (!room && members.some(m => ids.includes(m.id) && !TP.members.some(now =>
      now.id === m.id && now.session === m.session && discussionMember(now)))) {
      $(".td-error", dialog).textContent = "A selected chat changed. Reopen the discussion setup.";
      return;
    }
    const body = {action:"start", topic:fields.topic.value.trim(), host:fields.host.value, members:ids,
      rounds:0, invite:fields.invite.value};
    const controls = Array.from(fields).filter(el => !el.disabled);
    controls.forEach(el => { el.disabled = true; });
    start.textContent = "Starting…";
    try { await submit(body); }
    finally {
      controls.forEach(el => { el.disabled = false; });
      start.textContent = "Start discussion";
    }
  };
}

function discussionPanel(dialog, d, submit) {
  dialog.innerHTML = `<header>
    <div class="td-name"><span class="td-label"></span><h3 id="td-title">${esc(d.topic)}</h3></div>
    <a class="icon-btn" href="#discuss/${encodeURIComponent(TP.id)}" aria-label="Open roundtable" title="Open roundtable">${ic("expand")}</a>
    <button class="icon-btn" type="button" aria-label="Close discussion">${ic("x")}</button>
  </header>
  <div class="td-members"><span class="grow"></span><div class="td-controls"></div></div>
  <div class="td-stream"></div>`;
  $("header button", dialog).onclick = () => dialog.close();
  const stream = bindDiscussionFeed($(".td-stream", dialog), d, submit);
  dialog.update = (current, pending) => {
    $(".td-label", dialog).textContent = discussionLabel(current);
    $(".td-members span", dialog).textContent = current.members.map(m =>
      m.handle + (m.id === current.host ? " (host)" : "")).join(" · ");
    discussionControls(dialog, current, pending);
    stream(current, pending);
  };
}

// Shared between the quick task dialog and the standalone table.
function bindDiscussionFeed(dialog, d, submit, face) {
  dialog.innerHTML = `  <div class="td-feed">
    <div id="tp-discuss-log" role="log" aria-label="Discussion messages" tabindex="0"></div>
    <button type="button" class="btn soft xs hidden" id="td-new"></button>
  </div>
  <div class="td-note"></div>
  <div class="td-error" role="alert"></div>
  <form>
    <textarea id="tp-discuss-input" maxlength="2000" rows="2" aria-label="Message the discussion" placeholder="Add a point for the next speaker…"></textarea>
    <button type="submit" class="btn primary sm" id="tp-discuss-send">${ic("send")}Send</button>
  </form>`;
  const input = $("#tp-discuss-input", dialog), send = $("#tp-discuss-send", dialog);
  input.value = discussionDrafts.get(d.id) || "";
  input.oninput = () => {
    if (input.value) discussionDrafts.set(d.id, input.value);
    else discussionDrafts.delete(d.id);
    send.disabled = input.disabled || !input.value.trim();
  };
  input.onkeydown = e => {
    if (!e.isComposing && e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault(); send.click();
    }
  };
  $("form", dialog).onsubmit = e => {
    e.preventDefault();
    if (!send.disabled) submit({action:"message", id:d.id, text:input.value.trim()});
  };
  const log = $("#tp-discuss-log", dialog), newer = $("#td-new", dialog);
  let count = 0, unseen = 0;
  const nearEnd = () => log.scrollHeight - log.clientHeight - log.scrollTop < 36;
  const read = () => { newer.classList.add("hidden"); unseen = 0; };
  log.onscroll = () => { if (nearEnd()) read(); };
  newer.onclick = () => { log.scrollTop = log.scrollHeight; read(); };
  return (current, pending) => {
    const canSpeak = ["active","paused"].includes(current.state) && !current.finishing;
    $(".td-note", dialog).textContent = current.detail || (current.finishing ? "The host will wrap up the discussion." :
      current.state === "paused" ? "Messages will be shared when the discussion resumes." : "");
    input.placeholder = current.phase === "waiting" ? "Reply to the host…" : "Add a point for the next speaker…";
    $("form", dialog).classList.toggle("hidden", !canSpeak);
    input.disabled = !canSpeak || pending;
    send.disabled = input.disabled || !input.value.trim();
    const messages = current.messages || [];
    if (messages.length === count) return;
    const follow = count === 0 || nearEnd();
    for (const msg of messages.slice(count)) {
      const member = (face ? current.members : TP.members).find(m => m.id === msg.author);
      const time = toSec(msg.ts);
      log.insertAdjacentHTML("beforeend", `<article data-author="${esc(msg.author)}" class="${msg.author === "user" ? "td-user" : ""}">
        <div>${face ? face(member, msg) : member ? taskAgentAvatar(member, "xs") : ic(msg.author === "user" ? "user" : "chat")}
          <b>${esc(discussionName(current, msg.author))}</b>
          <small>${msg.round ? "Round " + esc(msg.round) : ""}</small>
          <time>${time ? esc(new Date(time*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"})) : ""}</time>
        </div><div class="md">${md(msg.text)}</div></article>`);
    }
    if (follow) { log.scrollTop = log.scrollHeight; read(); }
    else {
      unseen += messages.length - count;
      newer.textContent = `${unseen} new message${unseen > 1 ? "s" : ""} ↓`;
      newer.classList.remove("hidden");
    }
    count = messages.length;
  };
}

function mountDiscussion() {
  const tid = TP.id, strip = $("#tp-discussion"), start = $("#tp-discuss"), open = $("#tp-discuss-open");
  let data, dialog;
  const close = () => { dialog?.close(); dialog?.remove(); dialog = null; };
  function update(value) {
    data = tpTask()?.context_sharing === "off" ? null : value;
    const d = data?.current, pending = discussionPending.has(tid);
    const live = discussionLive(d);
    const usable = data?.enabled && TP.members.some(discussionMember);
    start.classList.toggle("hidden", !usable || live);
    start.disabled = pending;
    strip.classList.toggle("hidden", !d);
    if (dialog?.id === "tp-discuss-panel") {
      if (!d || dialog.dataset.discussion !== d.id) close();
    } else if (!usable || live) close();
    if (!d) return;
    strip.dataset.state = d.state;
    open.title = d.topic;
    $(".td-open-hint", open).textContent = live ? "Join" : "View";
    $(".td-label", open).textContent = discussionLabel(d);
    $("b", open).textContent = d.topic;
    discussionControls(strip, d, pending);
    dialog?.update?.(d, pending);
  }
  async function submit(body) {
    if (discussionPending.has(tid) || !strip.isConnected || TP.id !== tid) return;
    const from = dialog;
    const current = () => strip.isConnected && TP.id === tid;
    const active = () => current() && dialog?.open && dialog === from;
    const release = body.action === "start" && TP.launch?.watch(from);
    discussionPending.add(tid);
    if (from) $(".td-error", from).textContent = "";
    update(data);
    try {
      const result = await post(`/api/tasks/${encodeURIComponent(tid)}/discussion`, body);
      if (body.action === "message") {
        discussionDrafts.delete(body.id);
        if (current() && dialog?.dataset.discussion === body.id) $("#tp-discuss-input", dialog).value = "";
      }
      if (current()) {
        if (body.action === "start" && active()) { discussionSetups.delete(tid); close(); }
        update(result);
      }
    } catch (e) {
      if (active()) $(".td-error", from).textContent = e.message;
      else if (current()) toast(e.message, true);
    } finally {
      if (release) release();
      discussionPending.delete(tid);
      if (current()) {
        update(data);
        if (active() && body.action === "message") $("#tp-discuss-input", from).focus();
        pollTaskPage();
      }
    }
  }
  function control(e) {
    const button = e.target.closest("[data-discuss]");
    if (button && !button.disabled && data?.current) submit({action:button.dataset.discuss, id:data.current.id});
  }
  strip.onclick = control;
  function show(setup) {
    if (dialog?.open || !strip.isConnected) return;
    const d = data?.current, members = TP.members.filter(discussionMember);
    if (setup ? !data?.enabled || !members.length || discussionLive(d) : !d) return;
    const el = dialog = document.createElement("dialog");
    el.className = "dlg td-dialog";
    el.setAttribute("aria-labelledby","td-title");
    el.id = setup ? "tp-discuss-setup" : "tp-discuss-panel";
    el.onclose = () => { el.remove(); if (dialog === el) dialog = null; };
    el.onclick = control;
    $("#tp").append(el);
    if (setup) discussionSetup(el, members, submit);
    else {
      el.dataset.discussion = d.id;
      discussionPanel(el, d, submit);
    }
    el.showModal();
    update(data);
  }
  start.onclick = () => show(true);
  open.onclick = () => show(false);
  return {update, close};
}

function renderCollaboration({exchanges = [], claims = [], conflicts = [], warning = ""} = {}) {
  const box = $("#tp-relay"), tid = TP.id;
  const sig = JSON.stringify([exchanges, claims, conflicts, warning]);
  if (box._sig === sig) return;
  box._sig = sig;
  const review = box._review;
  if (review?.open && !exchanges.some(x => JSON.stringify(x) === review._exchange)) review.close();
  const empty = !exchanges.length && !claims.length && !conflicts.length && !warning;
  box.classList.toggle("hidden", empty);
  if (empty) box.open = false;
  const live = exchanges.filter(x => TP_EXCHANGE_ACTIVE.has(x.status));
  const history = exchanges.filter(x => !TP_EXCHANGE_ACTIVE.has(x.status));
  const failed = x => ["blocked", "expired", "uncertain"].includes(x.status);
  const issues = history.filter(x => failed(x) && !x.dismissed);
  const dismissed = history.filter(x => failed(x) && x.dismissed);
  const count = (n, noun) => n + " " + noun + (n === 1 ? "" : "s");
  const files = claims.reduce((n, c) => n + c.paths.length, 0);
  const overlaps = new Set(conflicts.flatMap(c => c.paths)).size;
  const direction = x => x.direction === "reply" || ["queued", "delivering", "confirming", "delivered"].includes(x.status)
    ? `${x.to} → ${x.from}` : `${x.from} → ${x.to}`;
  const label = x => x.direction === "reply" && x.status === "blocked" ? "Reply blocked"
    : x.direction === "question" && x.status === "blocked" ? "Question blocked"
    : TP_EXCHANGE_STATUS[x.status] || x.status;
  const progress = live.length === 1 ? [label(live[0])] : Array.from(TP_EXCHANGE_ACTIVE, ([status, format]) => {
    const n = live.filter(x => x.status === status).length;
    return n && format(n);
  });
  const title = [
    warning, overlaps && count(overlaps, "file conflict"),
    live.length === 1 && !warning && !overlaps && !issues.length && !files && direction(live[0]),
    ...progress,
    issues.length && count(issues.length, "delivery issue"),
    files && count(files, "file") + " reserved",
  ].filter(Boolean).join(" · ") || count(exchanges.length, "agent exchange");
  const warn = !!(warning || conflicts.length || issues.length);
  box.classList.toggle("warning", warn);
  box.classList.toggle("active", !!live.length);
  $("summary span", box).innerHTML = ic(warn ? "alert" : live.length ? "clock" : "handoff") + esc(title);

  const time = sec => sec && new Date(sec * 1000).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"});
  const paths = row => row.paths.map(p => `<code>${esc(p)}</code>`).join(" ");
  const exchange = x => `<div class="tp-relay-row">
    <div class="grow"><b>${esc(direction(x))}</b> · ${esc(label(x))}
      <span class="muted">${esc(time(x.updated || x.created))}</span>
      ${x.detail ? `<div class="muted">${esc(x.detail)}</div>` : ""}</div>
    ${["waiting", "queued"].includes(x.status) ? `<button class="btn ghost xs" type="button" data-cancel="${esc(x.id)}"
      aria-label="Cancel relay from ${esc(x.to)} to ${esc(x.from)}"
      title="Stop forwarding this reply. The other agent will keep working.">Cancel relay</button>` : ""}
    ${failed(x) ? `<div class="tp-relay-actions">
      <button type="button" class="btn soft xs" data-view="${esc(x.id)}" aria-haspopup="dialog">View details</button>
      ${x.dismissed ? "" : `<button type="button" class="btn ghost xs" data-dismiss="${esc(x.id)}"
        title="Clear this warning and keep its history">Dismiss</button>`}</div>` : ""}</div>`;
  const list = $(".tp-relay-list", box);
  const expanded = $("details", list)?.open;
  list.innerHTML = (warning ? `<div class="tp-relay-row">${esc(warning)}</div>` : "")
    + conflicts.map(c => `<div class="tp-relay-row">${ic("alert")}<div>
      <b>${esc(c.requester)}</b> requested files reserved by <b>${esc(c.owner)}</b><div>${paths(c)}</div></div></div>`).join("")
    + live.map(exchange).join("")
    + claims.map(c => `<div class="tp-relay-row">${ic("file")}<div><b>${esc(c.owner)}</b>
      · Reserved until ${esc(time(c.expires))}<div>${paths(c)}</div></div></div>`).join("")
    + (issues.length > 1 ? `<div class="tp-relay-row"><b class="grow">Delivery issues</b>
      <button type="button" class="btn ghost xs" data-dismiss-all title="Clear these warnings and keep their history">Dismiss all</button></div>` : "")
    + issues.map(exchange).join("")
    + history.filter(x => !failed(x)).map(exchange).join("")
    + (dismissed.length ? `<details${expanded ? " open" : ""}><summary>Dismissed issues (${dismissed.length})${ic("chev")}</summary>
      ${dismissed.map(exchange).join("")}</details>` : "");

  const base = `/api/tasks/${encodeURIComponent(tid)}/exchanges`;
  // Keep pending actions tied to this task, even when polling redraws the rows.
  const pending = box._pending ||= new Set();
  const disablePending = () => {
    for (const b of $$("button", list)) {
      b.disabled = b.hasAttribute("data-dismiss-all") ? pending.size > 0
        : pending.has(b.dataset.view || b.dataset.dismiss || b.dataset.cancel);
    }
  };
  disablePending();
  const submit = async (ids, path, body) => {
    if (TP.id !== tid || !box.isConnected || ids.some(id => pending.has(id))) return;
    ids.forEach(id => pending.add(id));
    disablePending();
    try {
      const data = await post(path, body);
      if (box.isConnected && data.status) toast(TP_EXCHANGE_STATUS[data.status] || data.status, failed(data));
    } catch (e) {
      if (box.isConnected) toast(e.message, true);
    } finally {
      if (box.isConnected) await pollTaskPage();
      ids.forEach(id => pending.delete(id));
      if (box.isConnected) disablePending();
    }
  };
  for (const button of $$("button", list)) {
    button.onclick = () => {
      if (TP.id !== tid || !button.isConnected || button.disabled) return;
      const {view, cancel, dismiss} = button.dataset;
      if (view) {
        const url = `${base}/${encodeURIComponent(view)}`;
        tpReviewExchange(box, history.find(x => x.id === view), url,
          token => submit([view], url + "/retry", {token}));
      } else if (cancel) submit([cancel], `${base}/${encodeURIComponent(cancel)}/cancel`, {});
      else if (dismiss || button.hasAttribute("data-dismiss-all")) {
        const ids = dismiss ? [dismiss] : issues.map(x => x.id);
        submit(ids, base + "/dismiss", {ids});
      }
    };
  }
}

/* ---------- timeline ---------- */
function stopTaskLive() {
  clearTimeout(TP.liveTimer);
  TP.liveReads?.abort();
  TP.liveReads = null;
}
function taskLiveMember(m) {
  const p = TP.pages.get(m.id);
  return m.agent === "agy" && m.state === "busy" && m.readable && !m.isolation_id && !TP.readErrors.has(m.id)
    && p?.state === "busy" && !p.saved && p.taskSession === m.session && p.taskNode === m.node;
}
function updateTaskLive(chat, inRender = false) {
  const rows = $$(".live-turn", chat);
  if (!rows.length && !$("[data-work-at]", chat)) return;
  const restore = !inRender && preserveChat(chat);
  for (const m of TP.members) {
    const page = TP.pages.get(m.id);
    if (m.agent !== "agy" || m.isolation_id || !page) continue;
    const row = rows.find(el => el.dataset.liveMember === m.id);
    const hasWork = updateGeminiWork(chat, page.gemini_work, m, Boolean(row));
    if (row) updateLiveTurn(row, page, page.messages?.at(-1), hasWork);
  }
  if (restore) restore();
}

// A rolling 80-message page can otherwise remove the message being read.
// Keep the overlapping prefix only while the reader is away from the end.
function taskReadingPage(prior, page) {
  if (!prior || page.saved || prior.saved || prior.taskSession !== page.taskSession || prior.taskNode !== page.taskNode
      || prior.session?.id !== page.session?.id || prior.session?.conversation !== page.session?.conversation
      || prior.session?.conversation_id !== page.session?.conversation_id
      || prior.transcript !== page.transcript || prior.messages_revision !== page.messages_revision
      || !prior.messages?.length || !page.messages?.length || page.first <= prior.first
      || page.first > prior.total || page.total < prior.total || chatAtEnd($("#tp-chat"))) return page;
  const count = page.first - prior.first;
  if (!Number.isSafeInteger(count) || count > prior.messages.length) return page;
  const previous = prior.messages[count];
  if (previous && (previous.ts !== page.messages[0].ts || previous.text !== page.messages[0].text)) return page;
  return {...page, first:prior.first, messages:prior.messages.slice(0, count).concat(page.messages),
    gemini_work:mergeGeminiWork(prior.gemini_work, page, prior.first)};
}
// Between roster polls, ask only working Gemini members for the tail. Don't let
// partial reads change permissions, the composer, approval prompts or saved pages.
function scheduleTaskLive(current) {
  if (document.hidden || !current() || !TP.members.some(taskLiveMember)) return;
  TP.liveTimer = setTimeout(async () => {
    if (document.hidden || !current()) return;
    const controller = TP.liveReads = new AbortController();
    const active = () => !controller.signal.aborted && current() && !document.hidden;
    let rebuild = false;
    await Promise.all(TP.members.filter(taskLiveMember).map(async m => {
      const prior = TP.pages.get(m.id);
      const valid = () => active() && TP.members.includes(m) && prior === TP.pages.get(m.id) && taskLiveMember(m);
      if (!Number.isSafeInteger(prior.total) || !Array.isArray(prior.messages)) return;
      try {
        const next = await api(tpReadUrl(m, "since=" + prior.total + "&limit=80"), {signal:controller.signal});
        if (!valid()) return;
        if (next.session?.id !== m.session || next.transcript !== prior.transcript
            || next.messages_revision !== prior.messages_revision || next.first !== prior.total
            || !Array.isArray(next.messages) || next.total !== next.first + next.messages.length) {
          // A log rewrite or a missed page requires a fresh snapshot.
          TP.pages.set(m.id, {...prior, state:null, draft:"", activity:""});
          rebuild = true;
          return;
        }
        const messages = next.messages.length ? prior.messages.concat(next.messages) : prior.messages;
        const first = next.total - messages.length;
        TP.pages.set(m.id, {...prior, state:next.state, draft:next.draft, activity:next.activity,
          messages, total:next.total, first, gemini_work:mergeGeminiWork(prior.gemini_work, next, first)});
        if (next.messages.length || next.state !== "busy") rebuild = true;
      } catch {
        if (valid()) { TP.readErrors.add(m.id); rebuild = true; }
      }
    }));
    if (!active()) return;
    if (rebuild) renderTimeline();
    else updateTaskLive($("#tp-chat"));
    scheduleTaskLive(current);
  }, 750);
}
async function pollTaskPage() {
  clearTimeout(TP.timer);
  stopTaskLive();
  const id = TP.id, links = TP.links;
  if (!id || !$("#tp")) return;
  // A restart response or a newer poll must win over delayed pre-restart rosters and session pages.
  const revision = ++TP.pollRevision;
  const current = () => TP.id === id && TP.pollRevision === revision;
  try {
    const updateLaunch = TP.launch?.receive();
    const data = await api(`/api/tasks/${encodeURIComponent(id)}/chats`);
    if (!current()) return;
    setPageMembers(data.participants || []);
    updateLaunch?.(data);
    TP.discussion?.update(data.discussion);
    renderCollaboration(data.collaboration || {});
    if (links === TP.links) updateTaskLinks(data.linked_chats || []);
    const openMember = $("#tp .tp-member[open]");
    if (openMember) memberReloads.get(openMember)?.();
    else renderMembers();
    const errors = new Set();
    await Promise.all(TP.members.filter(m => tpUsable(m) || tpSaved(m)).map(async (m) => {
      try {
        const saved = tpSaved(m), prior = TP.pages.get(m.id);
        // An offline transcript is a snapshot. Keep the older pages the user loaded.
        if (saved && prior?.saved && prior.taskSession === m.session && prior.messages?.length) return;
        // The screen too while the agent waits for an answer: the question is only on its terminal.
        const terminalOnly = !saved && !m.readable && m.agent !== "agy";
        const page = await api(tpReadUrl(m, terminalOnly ? "limit=1" : "limit=80", terminalOnly || m.state === "attention"));
        if (saved && !Array.isArray(page.messages)) { errors.add(m.id); return; }
        if (current()) TP.pages.set(m.id, taskReadingPage(prior, {...page, saved, taskSession:m.session, taskNode:m.node}));
      } catch { errors.add(m.id); } // Keep any verified messages during transient read failures.
    }));
    if (current()) {
      TP.readErrors = errors; TP.onLinks?.(false, true); renderTimeline(); renderComposer();
      scheduleTaskLive(current);
    }
  } catch (e) {
    if (current()) {
      for (const m of TP.members.filter(taskLiveMember)) TP.readErrors.add(m.id);
      renderTimeline();
      $("#tp-hint").textContent = e.message;
    }
  }
  if (current()) TP.timer = setTimeout(pollTaskPage, TP_POLL_MS);
}

async function earlierSaved(m, button) {
  const page = TP.pages.get(m.id);
  if (!page?.saved || !page.first || !tpSaved(m)) return;
  button.disabled = true;
  try {
    const older = await api(tpReadUrl(m, "limit=80&before=" + encodeURIComponent(page.first)), {cache:"no-store"});
    if (TP.pages.get(m.id) !== page || !tpSaved(tpReaderMember(m.node, m.session, m.id))) return;
    if (!older.messages?.length || older.first + older.messages.length !== page.first || older.total !== page.total
        || (m.agent === "agy" && older.messages_revision !== page.messages_revision)) {
      toast("The saved chat changed. Refreshing…");
      page.saved = false;
      return pollTaskPage();
    }
    TP.pages.set(m.id, {...page, first:older.first, has_more:older.has_more, messages:older.messages.concat(page.messages),
      gemini_work:mergeGeminiWork(page.gemini_work, older, older.first)});
    renderTimeline(true);
  } catch (e) { toast(e.message, true); }
  finally { button.disabled = false; }
}

function renderTimeline(earlier = false) {
  const chat = $("#tp-chat");
  if (!chat) return;
  const merged = [], screens = [];
  TP.members.forEach((m, order) => {
    const page = TP.pages.get(m.id);
    if (!page) return;
    if (!m.readable && !tpSaved(m)) {
      if (m.agent !== "agy" && page.screen && m.state !== "attention") screens.push({ m, screen: page.screen });
      return;
    }
    (page.messages || []).forEach((msg, i) => merged.push({ ...msg, text: msg.role === "user" ? tpUserText(msg.text) : msg.text,
      relayLabel: msg.role === "user" && tpRelayLabel(msg.text), taskParticipant: m,
      taskIndex:(page.first || 0) + i, taskKey: `${m.id}:${(page.first || 0) + i}`, _t: taskTimelineTime(msg.ts) ?? 0, _o: order, _i: i }));
  });
  merged.sort((a, b) => a._t - b._t || a._o - b._o || a._i - b._i);
  const busy = TP.members.filter((m) => m.state === "busy" && !TP.readErrors.has(m.id)), asking = TP.members.filter((m) => m.state === "attention");
  const sig = JSON.stringify([TP.members.map(m => [m.id, m.node, m.session, m.handle, m.role, m.state, m.history_available,
                                m.resume_available, pendingTaskRestart(m), TP.readErrors.has(m.id), TP.pages.get(m.id)?.first,
                                TP.pages.get(m.id)?.messages_revision, taskLiveMember(m)]),
                              merged.map((x) => [x.taskKey, x.text.length, x.relayLabel]), screens.map((s) => s.screen.length),
                              busy.map((m) => m.id), asking.map((m) => [m.id, TP.pages.get(m.id)?.state, TP.pages.get(m.id)?.screen_hash, TP.pages.get(m.id)?.screen || ""])]);
  if (sig === TP.sig) return updateTaskLive(chat);
  TP.sig = sig;
  const restore = preserveChat(chat, TP.pages, earlier);
  let html = merged.length || screens.length ? renderMessages(merged, "idle", TP.members[0], false, null, 0, false,
    member => chatFileDir(TP.pages.get(member.id)?.session || taskMemberSession(member), tpTask(), member.node)) : "";
  const older = TP.members.filter(m => tpSaved(m) && TP.pages.get(m.id)?.saved && TP.pages.get(m.id)?.first > 0);
  if (older.length) html = older.map(m => `<div><button class="btn ghost xs" data-tp-older="${esc(m.id)}">Load earlier messages · ${esc(m.handle)}</button></div>`).join("") + html;
  html += screens.map(({ m, screen }) => `<div class="turn assistant">${taskAgentAvatar(m)}<div class="body">
    <div class="msg-agent-name">${esc(m.handle)} <small class="muted">terminal screen</small></div>
    <pre class="tp-screen">${esc(screen.split("\n").filter((l) => l.trim()).slice(-14).join("\n"))}</pre></div></div>`).join("");
  html += busy.map((m) => taskLiveMember(m) ? liveTurn(taskAgentAvatar(m), m)
    : `<div class="typing">${taskAgentAvatar(m)}<span class="dots"><span></span><span></span><span></span></span>${esc(m.handle)} is working…</div>`).join("");
  html += asking.map(m => {
    const page = TP.pages.get(m.id);
    if (!TP.readErrors.has(m.id) && page?.taskNode === m.node && page.taskSession === m.session) {
      const card = geminiQuestion(page, m, TP.id);
      if (card) return card;
    }
    return tpAskCard(m, page?.screen || "");
  }).join("");
  for (const m of TP.members) {
    const error = TP.readErrors.has(m.id);
    if (tpUsable(m) && !error) continue;
    const detail = error ? "Could not load messages. Retrying…"
      : pendingTaskRestart(m) || m.state === "starting" ? "Connecting…"
      : tpSaved(m) ? "Disconnected · Read only" : "Chat unavailable";
    const hint = !m.isolation_id && m.resume_available === true ? " Choose Resume chat from the agent’s menu." : "";
    html += `<div class="tp-ask" role="status">${ic("clock")}<span><b>${esc(m.handle)}</b> · ${detail}${hint}</span></div>`;
  }
  chat.innerHTML = html || tpEmpty();
  updateTaskLive(chat, true);
  bindGeminiQuestions(chat);
  hydrateIcons(chat);
  $$("[data-tp-older]", chat).forEach((b, i) => (b.onclick = () => earlierSaved(older[i], b)));
  $$("[data-tp-key]", chat).forEach((b) => (b.onclick = () => tpKey(b.dataset.tpMember, b.dataset.tpKey, b)));
  const add = $("#tp-empty-add", chat);
  if (add) add.onclick = () => openAddMember();
  restore();
}

/* Approval cards keep unrecognized prompts in the terminal. */
const tpSentKeys = new Map();

// A Codex MCP menu is a table, not the Yes / No command prompt. Verify the complete
// table including descriptions. A hidden header is possible on short terminals.
function tpCodexToolApproval(lines) {
  const rows = lines.slice(-80).map(s => s.trim()).filter(s => s && !/^[─━═╌╰╯└┘-]{3,}$/.test(s));
  if (!/^enter to submit\s*\|\s*esc to cancel$/i.test(rows.pop() || "")) return null;
  const entry = /^([❯›»>]?)\s*(\d+)\.\s+(.+)$/;
  const start = rows.findLastIndex(s => entry.exec(s)?.[2] === "1");
  if (start < 0) return null;
  const items = [];
  let cursors = 0;
  for (const line of rows.slice(start)) {
    const match = entry.exec(line);
    if (!match) {
      items[items.length - 1] += " " + line;
      continue;
    }
    if (match[2] !== String(items.length + 1)) return null;
    if (match[1]) cursors++;
    items.push(match[3]);
  }
  if (cursors !== 1 || ![2, 4].includes(items.length)) return null;
  const choices = [{mode:"once", label:"Allow once", name:"Allow", text:"Run the tool and continue"}];
  if (items.length === 4) choices.push(
    {mode:"remember", label:"Allow for this session", text:"Run the tool and remember this choice for this session"},
    {mode:"remember", label:"Always allow", text:"Run the tool and remember this choice for future tool calls"}
  );
  choices.push({mode:"deny", label:"Cancel", text:"Cancel this tool call"});
  for (const [i, o] of choices.entries()) {
    if (items[i].replace(/\s+/g, " ") !== (o.name || o.label) + " " + o.text) return null;
    o.key = String(i + 1);
  }
  const context = rows.slice(0, start);
  const field = context.findLastIndex(line => /^Field \d+\s*\/\s*\d+$/i.test(line));
  if (field >= 0 && !/^Field 1\s*\/\s*1$/i.test(context[field])) return null;
  const head = field >= 0 ? field + 1 : context.findLastIndex(line => /^Allow\b/i.test(line));
  if (head < 0 || head >= context.length) {
    return context.length ? null : {prompt:"Allow this tool call?", details:"Check Terminal for the tool and arguments.", choices};
  }
  const end = context.findIndex((s, i) => i >= head && s.endsWith("?"));
  if (end < head) return null;
  const prompt = context.slice(head, end + 1).join(" ");
  if (!/^Allow\b.*\btool\b.*\?$/i.test(prompt)) return null;
  return {prompt, details:context.slice(end + 1).join("\n"), choices};
}

function tpApproval(screen, agent) {
  const lines = screen.split(/\r?\n/).map(s => s.replace(/^\s*│(.*)│\s*$/, "$1").trimEnd());
  if (agent === "codex") {
    const tool = tpCodexToolApproval(lines);
    if (tool) return tool;
  }
  const question = /^(?:(?:do you want to|would you like to) (?:run|execute|allow|proceed|edit|create|make|accept|apply|use|continue|approve|read|write)\b|allow\s+).*\?(?:\s*(?:\[y\/n\]|\(y\/n\)))?$/i;
  const start = lines.findLastIndex(s => question.test(s.trim()));
  if (start < 0 || lines.length - start > 80) return null;
  const prompt = lines[start].trim(), rest = lines.slice(start + 1);
  // A plain "Yes" must not be relabelled as one-time consent to a standing permission.
  if (/\b(?:always|permanent(?:ly)?|for (?:this|the) session|remember|all future|don['’]t ask)\b/i.test(prompt)) return null;
  const option = /^([❯›»>]?)\s*([1-5])[.)]\s+(.+)$/;
  const first = rest.findIndex(s => option.test(s.trim()));
  const choices = [];
  if (first < 0) {
    if (!/(\[y\/n\]|\(y\/n\))$/i.test(prompt) || rest.some(s => s.trim())) return null;
    choices.push({key:"y", mode:"once", text:"Yes"}, {key:"n", mode:"deny", text:"No"});
  } else {
    let cursor = 0, footer = false;
    for (const row of rest.slice(first)) {
      const line = row.trim();
      if (!line || /^[─━═╌╰╯└┘-]+$/.test(line)) continue;
      if (/^(?:(?:press )?enter to (?:confirm|select)|esc to (?:cancel|go back)|↑\/?↓ to navigate)\b/i.test(line)) {
        footer = true;
        continue;
      }
      if (footer) return null;
      const match = option.exec(line);
      if (!match) {
        // Long permission rules often wrap in narrower panes.
        if (choices.at(-1)?.mode !== "remember" || !/^\s{3,}\S/.test(row) || /^\d+[.)]/.test(line)) return null;
        choices.at(-1).text += " " + line;
        continue;
      }
      const [, marker, key, text] = match;
      if (marker) cursor++;
      const mode = /^(?:yes(?:, (?:proceed|allow once|just this once))?|allow once|allow this time)(?: \([yY]\))?$/i.test(text) ? "once"
        : /^(?:no(?:, and tell Codex what to do differently)?|deny|reject|cancel)(?: \((?:esc|n)\))?$/i.test(text) ? "deny"
        : /^(?:yes, (?:and )?(?:don['’]t ask|always allow|allow all|allow for)|always allow|allow always|allow for this session)\b/i.test(text) ? "remember" : "";
      if (!mode || choices.some(o => o.key === key || o.mode === mode)) return null;
      choices.push({key, text, mode});
    }
    if (cursor !== 1 || !choices.some(o => o.mode === "deny") || !choices.some(o => o.mode === "once")) return null;
  }
  // Codex puts the proposed command after the question, Claude puts it before.
  const before = lines.slice(0, start);
  const boundary = before.findLastIndex(s => /^(?:[─━═╌-]{5,}|(?:Bash command|Tool use|MCP tool|Edit file|Create file)\s*$)/i.test(s.trim()));
  const previous = boundary < 0 ? [] : before.slice(boundary + (/^[─━═╌-]/.test(before[boundary].trim()) ? 1 : 0));
  const details = rest.slice(0, Math.max(first, 0)).join("\n").trim() || previous.join("\n").trim();
  if (/^(do you want to proceed|would you like to run the following command)\?/i.test(prompt) && !details) return null;
  return {prompt, details, choices};
}

function tpApprovalFor(m) {
  const page = TP.pages.get(m.id);
  if (m.kind !== "tmux" || m.state !== "attention" || page?.state !== "attention" || page.saved
      || page.taskSession !== m.session || page.taskNode !== m.node || TP.readErrors.has(m.id)
      || !page.screen || !/^[0-9a-f]{12}$/.test(page.screen_hash)) return null;
  return tpApproval(page.screen, m.agent);
}

function tpAskCard(m, screen) {
  const request = tpApprovalFor(m), hash = TP.pages.get(m.id)?.screen_hash;
  const route = tpUrl(m).replace("?", "/keys?");
  const sent = tpSentKeys.get(route);
  const option = (o, label) => `<button type="button" class="btn ghost sm tp-choice-${o.mode}"
    data-tp-member="${esc(m.id)}" data-tp-key="${o.key}" title="${esc(o.text)}">${label} <kbd>${o.key}</kbd></button>`;
  const rules = request?.choices.filter(o => o.mode === "remember") || [];
  const controls = sent && sent.hash === hash ? `<span role="status">${esc(sent.note)}</span>`
    : !request ? "Review this prompt in Terminal to respond."
    : `<div class="tp-ask-keys">${request.choices.filter(o => o.mode !== "remember").map(o =>
      option(o, o.label || (o.mode === "once" ? "Allow once" : "Deny"))).join("")}</div>
      ${rules.length ? `<details class="tp-ask-rule"><summary>Review future permissions</summary>
        ${rules.map(rule => `<div class="tp-ask-scope"><p>${esc(rule.text)}</p>
          ${option(rule, rule.label || "Allow and remember")}</div>`).join("")}</details>` : ""}`;
  const preview = request ? request.details : screen.split("\n").filter(s => s.trim()).slice(-5).join("\n");
  return `<section class="tp-approval" data-route="${esc(route)}" data-hash="${esc(hash)}">
    <div class="tp-ask-head">${taskAgentAvatar(m)}<strong>${esc(m.handle)}</strong>
      <span>${request ? "Approval needed" : "Input needed"}</span>
      <a href="${sessHash(m.node, m.session, TP.id, m.id)}&amp;tab=screen">${ic("terminal")} Terminal</a>
    </div>
    ${request ? `<div class="tp-ask-prompt">${esc(request.prompt)}</div>` : ""}
    ${preview ? `<pre class="tp-ask-preview" tabindex="0">${esc(preview)}</pre>` : ""}
    ${screen ? `<details class="tp-ask-raw"><summary>View original prompt</summary>
      <pre class="tp-screen" tabindex="0">${esc(screen)}</pre></details>` : ""}
    <div class="tp-ask-decide">${controls}</div>
  </section>`;
}

async function tpKey(memberId, keyName, button) {
  const m = TP.members.find(x => x.id === memberId);
  if (!m || !button.isConnected || button.disabled || state.route !== "t/" + TP.id) return;
  const choice = tpApprovalFor(m)?.choices.find(o => o.key === keyName);
  const card = button.closest(".tp-approval"), route = tpUrl(m).replace("?", "/keys?");
  const hash = TP.pages.get(memberId)?.screen_hash;
  if (!choice || button.dataset.tpKey !== keyName || button.dataset.tpMember !== memberId
      || card?.dataset.route !== route || card.dataset.hash !== hash || tpSentKeys.get(route)?.hash === hash
      || (choice.mode === "remember" && !button.closest("details[open]"))) return;
  // Do not replay uncertain keystrokes, including after the timeline was redrawn by another member.
  const sent = {hash, note:"Sending response…"};
  tpSentKeys.set(route, sent);
  if (tpSentKeys.size > 256) tpSentKeys.delete(tpSentKeys.keys().next().value);
  $$("button", card).forEach(b => { b.disabled = true; });
  const status = $(".tp-ask-decide", card);
  status.textContent = sent.note;
  try {
    const reply = await post(route, {keys:[keyName], screen_hash:hash});
    if (reply?.ok !== true) throw new Error("Terminal response not confirmed.");
    sent.note = "Response sent. Check Terminal if the prompt stays open.";
  } catch (e) {
    sent.note = "Response unconfirmed. Check Terminal before trying again.";
    if (card.isConnected) toast(e.message, true);
  }
  status.textContent = sent.note;
  if (TP.id && state.route === "t/" + TP.id && TP.members.some(x => x.id === memberId && tpUrl(x).replace("?", "/keys?") === route)) {
    TP.sig = "";
    setTimeout(pollTaskPage, 400);
  }
}

const TP_DISCUSS_HEADER = /^\[AIHub discussion d[a-f0-9]{12}-(\d+) · (T-\d+) · (@[^\s\]]+)\]\r?\n([^\r\n]*)/;
const TP_RELAY_HEADER = /^\[AIHub (question|reply) [\w-]+ · (T-\d+) · (@[^\s\]]+) → (@[^\s\]]+)\]\r?\n/;
function tpRelayLabel(text) {
  const turn = TP_DISCUSS_HEADER.exec(text);
  if (turn) return (turn[2] === TP.id ? "" : turn[2] + " · ") + `Discussion · Turn ${turn[1]} · ${turn[3]}`;
  const m = TP_RELAY_HEADER.exec(text);
  if (!m) return "";
  return (m[2] === TP.id ? "" : m[2] + " · ") + (m[1] === "question" ? "Question" : "Reply") + ` · ${m[3]} → ${m[4]}`;
}

function tpUserText(text) {
  const turn = TP_DISCUSS_HEADER.exec(text);
  if (turn) return turn[4].trim() || "Discussion";
  if (TP_RELAY_HEADER.test(text)) return text.replace(TP_RELAY_HEADER, "").split(/^\[AIHub relay\]/m, 1)[0].trim();
  // AIHub's notes to the agent (context, status request, scope, wait) are not what the user wrote.
  let out = (text || "").replace(/^\[AIHub guidance [\w-]+\][^\n]*\n+/, "")
    .replace(/\n*\[AIHub memory\][^\n]*/g, "")
    .replace(/\n*\[AIHub task context: T-\d+\][^\n]*\n[^\n]*/g, "")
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
function setTarget(id, render = true) {
  TP.draft.recipient = null;
  TP.target = id;
  if (!tpLead()) LS.set("aihub.tp-target:" + TP.id, id);
  if (render) renderComposer();
}
function currentTarget() {
  const recipient = TP.draft?.recipient;
  if (recipient?.id === "all" || (!recipient && TP.target === "all")) return "all";
  if (recipient) return TP.members.find(m => m.id === recipient.id &&
    taskMemberContinues(m, recipient.node, recipient.session)) || null;
  return TP.members.find((m) => m.id === TP.target) || tpLead() || TP.members.find(tpUsable) || TP.members.find(tpSaved) || null;
}

function followupModesForTask(m) {
  return m?.state === "busy" && Array.isArray(m.followups) ? m.followups : [];
}

const isolatedRecipient = target => target === "all" ? TP.members.some(m => m.isolation_id) : !!target?.isolation_id;
const tpAddress = value => value.match(/^\s*(@[\p{L}\p{N}_-]+)\s+/u)?.[1].toLowerCase();
function tpMessageText(value, target) {
  const handle = target === "all" ? "@all" : target?.handle;
  return (handle && tpAddress(value) === handle ? value.trimStart().slice(handle.length) : value).trim();
}

function renderComposer() {
  const to = $("#tp-to");
  const draft = TP.draft;
  if (!to || !draft) return;
  // Resolve pasted/typed mentions before checking availability or attachment support.
  // A roster refresh must never rebind an existing draft, even if a handle is reused.
  const value = $("#tp-input").value, address = tpAddress(value);
  if (address && (!draft.recipient || address !== tpAddress(draft.text))) {
    const hit = address === "@all" ? "all" : TP.members.find(m => m.handle === address)?.id;
    if (hit) setTarget(hit, false);
  }
  draft.text = value;
  if (!draft.text && !draft.files.length && !draft.sending) {
    // Sending or discarding a draft ends the override. A freshly picked chip has no draft yet.
    if (draft.recipient && tpLead()) TP.target = tpLead().id;
    draft.recipient = null;
  }
  const target = currentTarget();
  const isolated = isolatedRecipient(target);
  const modes = followupModesForTask(target), picker = $("#tp-followup");
  const attachments = modes.length && followupAttachments(target, isolated);
  const images = attachments === "images";
  const attach = $("#tp-attach"), picking = selectingOriginals($("#tp-input"));
  const session = originalSession(target, isolated);
  attach.disabled = picking;
  attach.classList.toggle("hidden", modes.length ? !attachments : isolated);
  attach.title = session ? originalPickerHint : images ? "Attach images" : "Attach files or images";
  attach.setAttribute("aria-label", attach.title);
  $("#tp-file").accept = images ? desktopImageAccept : "";
  $("#tp-image-note").classList.toggle("hidden", !(isolated && images));
  $("#tp-input").placeholder = attachments === "files" ? "Guide the agent… (paste or drop files)"
    : images ? "Guide the agent… (paste or drop images)"
    : target?.lead && !modes.length ? "Message the lead… (@ to switch)"
    : isolated || modes.length ? "Message the agents… (@ to choose who)"
    : "Message the agents… (@ to choose who; paste or drop files)";
  if ((draft.text || draft.files.length) && target && !draft.recipient) {
    draft.recipient = target === "all" ? {id:"all"} : {id:target.id, node:target.node, session:target.session};
  }
  to.innerHTML = target === "all" ? `<span class="tp-chip">${ic("layers")}@all</span>`
    : target ? `<span class="tp-chip">${taskAgentAvatar(target, "xs")}${esc(target.handle)}${target.role ? `<small class="member-role">${esc(target.role)}</small>` : ""}${target.lead ? "<small>Lead</small>" : ""}</span>` : "";
  to.title = "Type @ at the start of a message to choose who gets it";
  const text = tpMessageText(value, target);
  const claude = target?.agent === "claude" && modes.length;
  const key = target?.id && "task:" + TP.id + ":" + target.id;
  const {selected, held} = followupChoice(picker, key, modes, Boolean(text || TP.files.length), target?.state === "idle", TP.sending);
  picker.options[0].textContent = claude ? "Queue guidance" : "Steer current turn";
  picker.options[1].disabled = !modes.includes("queue");
  picker.options[1].hidden = picker.options[1].disabled && !held;
  if (picker.value !== selected) picker.value = selected;
  picker.classList.toggle("hidden", !modes.length);
  picker.disabled = TP.sending || (!held && modes.length < 2);
  const blocked = target === "all" ? !TP.members.some(m => m.state === "idle" && !m.delivery)
    : held || target && (target.delivery?.state === "pending" || (target.state !== "idle" && !modes.length));
  const files = TP.files.map(item => item.file);
  const restricted = originalMismatch(files, session) ? originalRecipientHint
    : modes.length ? followupIssue(text, false, target, files, isolated)
    : isolated && TP.files.length ? "Remove files to message an isolated agent" : "";
  const next = picker.value === "queue";
  const action = !modes.length ? "Send" : claude ? "Queue guidance for Claude" : next ? "Queue for the next turn" : "Steer the current turn";
  $("#tp-send").title = action;
  $("#tp-send").setAttribute("aria-label", action);
  const uploading = TP.files.some((f) => !f.complete);
  $("#tp-send").disabled = TP.sending || picking || (!text && !TP.files.length) || uploading || !target || blocked || restricted;
  const missing = !target && !!draft.recipient && TP.members.length > 0;
  $("#tp-hint").classList.toggle("recipient-missing", missing);
  $("#tp-hint").textContent = TP.sending ? "Sending…" : picking ? "Checking local files…" : uploading ? "Uploading files…" : !TP.members.length ? "Add an agent first"
    : missing ? "Recipient changed. Type @ to choose again."
    : restricted ? restricted
    : target === "all" ? "Idle agents only"
    : tpSaved(target) ? "Read only"
    : target?.state === "attention" ? (tpApprovalFor(target) || TP.pages.get(target.id)?.question ? "Respond above" : "Review the prompt in Terminal")
    : held ? "" : blocked ? `${target.handle} is ${target.state}`
    : claude ? "After the current step" : modes.length ? (next ? "After this turn" : target.agent === "agy" ? "After the current step" : "May wait for the current step")
    : TP.members.length > 1 ? "@ to switch" : "";
}

/* ---- attachments: session-bound originals and resumable uploaded copies ---- */
const TP_CHUNK = 1024 * 1024;

function tpAttachmentChoice(copy) {
  const input = $("#tp-input"), draft = TP.draft, target = currentTarget(), hash = location.hash;
  const session = originalSession(target, isolatedRecipient(target));
  return {
    input, scope: {hash}, session, copy, add: tpAddFiles, render: renderComposer,
    current: () => {
      if (TP.draft !== draft || hash !== location.hash || $("#tp-input") !== input) return false;
      const now = currentTarget();
      return now?.id === target?.id && now?.session === target?.session && now?.node === target?.node
        && session === originalSession(now, isolatedRecipient(now));
    }
  };
}

function tpAddFiles(list) {
  const target = currentTarget(), isolated = isolatedRecipient(target);
  if (followupModesForTask(target).length) {
    const issue = followupIssue("", false, target, [...list], isolated);
    if (issue) return toast(issue, true);
  } else if (isolated) return toast(isolatedFileHint, true);
  for (const file of [...list]) {
    const original = file instanceof LocalOriginal;
    const item = { file, id: original ? file.id : chatRequestId(), size: file.size, offset: 0, complete: original,
                   error: "", thumb: attachmentThumb(file) };
    TP.files.push(item);
    if (!original) tpUpload(item);
  }
  renderFiles();
  renderComposer();
}

function pruneTaskDrafts(tasks) {
  for (const [id, draft] of tpDrafts) {
    if (tasks.some(t => t.id === id)) continue;
    for (const item of draft.files) {
      item.cancelled = true;
      if (item.thumb) URL.revokeObjectURL(item.thumb);
    }
    tpDrafts.delete(id);
  }
}

async function tpUpload(item) {
  const path = `/api/chat-uploads/${item.id}`;
  const update = () => { if (TP.files.includes(item)) { renderFiles(); renderComposer(); } };
  const accept = (r) => { item.offset = r.offset; item.complete = r.complete; update(); };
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
    if (!item.complete) { item.error = e.message; update(); }
  }
}

function renderFiles() {
  const box = $("#tp-chips");
  if (!box) return;
  box.innerHTML = TP.files.map((item, i) => {
    if (item.file instanceof LocalOriginal) return originalChip(item.file, item.thumb, i, true);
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
  const m = before.match(/(?:^|\s)@([\p{L}\p{N}_-]*)$/u);
  return m ? m[1].toLowerCase() : null;
}

function renderSuggestions() {
  const box = $("#tp-suggest"), q = mentionQuery();
  // A custom role can match another agent's address or @all. Keep addresses first.
  const rank = ({handle, m}) => {
    const name = handle.slice(1).toLowerCase();
    if (name === q) return 0;
    if (name.includes(q)) return 1;
    return m?.role?.toLowerCase().includes(q) ? 2 : 3;
  };
  const options = q === null ? [] : [...TP.members.map((m) => ({ id: m.id, handle: m.handle, m })),
    ...(TP.members.length > 1 ? [{ id: "all", handle: "@all" }] : [])]
    .filter(o => rank(o) < 3).sort((a, b) => rank(a) - rank(b));
  box.classList.toggle("hidden", !options.length);
  box.innerHTML = options.map((o, i) => `<button type="button" class="${i === 0 ? "on" : ""}" data-pick="${esc(o.id)}">
    ${o.m ? taskAgentAvatar(o.m, "xs") : ic("layers")}<b>${esc(o.handle)}</b>
    <small class="muted">${o.m ? `${o.m.role ? esc(o.m.role) + " · " : ""}${o.m.lead ? "Lead · " : ""}${esc(agentInfo(o.m).label)} on ${esc(o.m.node)}${o.m.model ? " · " + esc(modelLabel(o.m.model)) : ""}` : "every idle agent"}</small></button>`).join("");
  $$("[data-pick]", box).forEach((b) => (b.onmousedown = (e) => { e.preventDefault(); pickMention(b.dataset.pick); }));
}

function pickMention(id) {
  const input = $("#tp-input"), pos = input.selectionStart;
  const handle = id === "all" ? "@all" : TP.members.find(m => m.id === id)?.handle;
  if (!handle) return renderSuggestions();
  let before = input.value.slice(0, pos).replace(/(^|\s)@[\p{L}\p{N}_-]*$/u, "$1");
  // An earlier typed address (especially @all) must not override a later explicit choice.
  const prior = tpAddress(before);
  if (prior && (prior === "@all" || TP.members.some(m => m.handle === prior))) {
    before = before.replace(/^\s*\S+/, handle);
  }
  input.value = before + input.value.slice(pos);
  input.setSelectionRange(before.length, before.length);
  setTarget(id);
  renderSuggestions();
  input.focus();
}

function onComposerKey(e) {
  if (e.isComposing || e.keyCode === 229) return;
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
  if (e.key === "Escape" && !e.target.value && !TP.files.length && !TP.sending && tpLead()) setTarget(tpLead().id);
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendFromComposer(); }
}

async function sendFromComposer() {
  const input = $("#tp-input");
  const draft = TP.draft, taskId = TP.id;
  if (!draft || !input || state.route !== "t/" + taskId) return;
  renderComposer();
  if ($("#tp-send").disabled) return;
  const original = input.value;
  const target = currentTarget();
  const text = tpMessageText(original, target);
  const followup = followupModesForTask(target).length ? $("#tp-followup").value : "";
  if (followup && /^[!/]/.test(text)) return;
  const uploadIds = TP.files.map((f) => f.id);
  const payload = followup ? { text, followup } : { text };
  if (target === "all") payload.request_id = chatRequestId();
  if (!followup || uploadIds.length) payload.upload_ids = uploadIds;
  const targets = target === "all" ? TP.members.filter((m) => m.state === "idle" && !m.delivery) : [target];
  if (!targets.length) { toast("No agent is idle right now.", true); return; }
  // Capture all routes while this task is still active, including the later recipients of @all.
  const deliveries = targets.map(m => ({handle:m.handle, url:tpUrl(m).replace("?", "/send?")}));
  draft.sending = true; renderComposer();
  const failed = [];
  for (const {url, handle} of deliveries) {
    try {
      const result = await post(url, payload);
      if (result?.ok !== true || (followup && result.followup !== followup))
        throw new Error("Delivery unconfirmed. Check the terminal before retrying.");
      if (followup) toast(taskId + " · " + followupReceipt(followup, result, target.agent));
    } catch (e) { failed.push(handle + ": " + e.message); }
  }
  draft.sending = false;
  const active = TP.draft === draft && TP.id === taskId;
  if (failed.length < deliveries.length) {
    if (draft.text === original) {
      draft.text = "";
      const current = active && $("#tp-input");
      if (current && current.value === original) { current.value = ""; autoGrow(current); renderSuggestions(); }
    }
    draft.files = draft.files.filter(file => {
      if (!uploadIds.includes(file.id)) return true;
      if (file.thumb) URL.revokeObjectURL(file.thumb);
      return false;
    });
  }
  if (failed.length) toast(taskId + " · " + failed.join(" · "), true);
  if (!active) {
    if (!draft.text && !draft.files.length && tpDrafts.get(taskId) === draft) tpDrafts.delete(taskId);
    return;
  }
  renderFiles();
  renderComposer();
  pollTaskPage();
}
