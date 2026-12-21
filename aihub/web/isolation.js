"use strict";
/* Isolated Claude sessions. File exchange is scoped to an immutable isolation id,
 * never to a display name, tmux pane or the current composer selection. */
function isolationOption(root, project, task = false) {
  const directory = task ? null : $("#new-cwd").closest("label");
  const brief = task && $("#am-brief"), message = task ? $("#am-text") : $("#new-prompt");
  const placeholder = message.dataset.originalPlaceholder ??= message.placeholder;
  const hint = "Claude uses dedicated MCP tools. Private names use project aliases. You review each file in both directions.";
  root.innerHTML = `<label class="iso-option"><input type="checkbox" aria-label="Isolated agent">
    <span><b>Isolated agent</b><small>${hint}</small></span></label>
    <label class="field hidden"><span>Project</span><select aria-label="Isolation project"></select></label>`;
  const check = $("input", root), select = $("select", root);
  const available = !!project || (!task && state.projects.length > 0);
  if (!available) $("small", root).textContent = task ? "Choose a project for this task first." : "Create a project first.";
  if (!project && !task) {
    select.add(new Option("Choose a project…", ""));
    for (const p of state.projects) select.add(new Option(p.title || p.slug, p.slug));
    if (state.projects.some(p => p.slug === state.project)) select.value = state.project;
  }
  const checked = () => check.checked && !check.disabled;
  function sync() {
    if (brief) brief.classList.toggle("hidden", checked());
    message.placeholder = checked() ? "Describe the task and name any files. Leave blank to set up private names first." : placeholder;
    if (task && available) $("small", root).textContent = checked()
      ? "Claude gets your message with project aliases. No task brief or shell access. Review each file in both directions." : hint;
    directory?.classList.toggle("hidden", checked());
    select.required = checked() && !project && !task;
    select.closest("label").classList.toggle("hidden", !select.required);
  }
  check.onchange = sync;
  return {
    configure(node, preset, start) {
      const supported = start && node === "mac" && preset === "claude" &&
        state.nodes.some(n => n.name === node && n.claude_isolation === true);
      root.classList.toggle("hidden", !supported);
      check.disabled = !supported || !available;
      if (check.disabled) check.checked = false;
      sync();
    },
    checked, project: () => project || select.value
  };
}

function sessionIsolation() {
  const s = state.cur;
  if (!s) return null;
  const member = sessionTaskMember(s);
  if (member?.isolation_id) return member;
  const current = state.sessions.find(row => sameS(s, row));
  return [state.read?.session, current, s].find(row => row?.isolation_id);
}

function renderIsolationBar(bar, agents) {
  if (!bar) return;
  const rows = agents.filter(m => /^[a-f0-9]{32}$/.test(m.isolation_id));
  bar.classList.toggle("hidden", !rows.length);
  const html = rows.map(m => `<button type="button" class="btn xs ${m.isolation_pending ? "soft" : "ghost"}" data-isolation="${m.isolation_id}" title="Review files">
    ${ic("shield")}<span>Isolated${m.handle ? " · " + esc(m.handle) : ""}</span>
    ${m.isolation_pending ? `Files <b>${esc(m.isolation_pending)} pending</b>` : "Review files"}${ic("chev")}</button>`).join("");
  if (bar.dataset.html === html) return;
  bar.dataset.html = html;
  bar.innerHTML = html;
  for (const [i, button] of $$("button", bar).entries()) {
    button.onclick = () => openIsolation(rows[i], bar.id === "tp-isolation");
  }
}

function openIsolation(agent, task) {
  const id = agent.isolation_id, hash = location.hash, path = `/api/isolation/${id}`;
  const dlg = document.createElement("dialog");
  dlg.className = "dlg wide iso-dialog";
  dlg.setAttribute("aria-labelledby", "iso-title");
  dlg.innerHTML = `<header>${ic("shield")}<div class="grow"><h3 id="iso-title">File review</h3>
    <small>${esc([task ? TP.id : state.sessionTaskId, agent.handle || agent.name || "Claude", "Isolated"].filter(Boolean).join(" · "))}</small></div>
    <button type="button" class="icon-btn" aria-label="Close file review">${ic("x")}</button></header>
    <section></section><div class="err" role="alert"></div>`;
  document.body.append(dlg);
  const body = $("section", dlg), error = $(".err", dlg), subtitle = $("header small", dlg);
  const agentLabel = subtitle.textContent;
  let timer, revision = 0, writing = false, edited = false;
  function active(ticket) {
    if (!dlg.open || ticket !== revision) return false;
    const live = task ? TP.members.find(m => m.id === agent.id) : sessionIsolation();
    if (location.hash !== hash || live?.isolation_id !== id) {
      dlg.close();
      return false;
    }
    return true;
  }
  const discard = () => !writing && (!edited || confirm("Discard your changes to this draft?"));
  $("header button", dlg).onclick = () => { if (discard()) dlg.close(); };
  dlg.oncancel = e => { if (!discard()) e.preventDefault(); };
  const leave = () => { if (hash !== location.hash) dlg.close(); };
  window.addEventListener("hashchange", leave);
  dlg.onclose = () => {
    clearTimeout(timer);
    window.removeEventListener("hashchange", leave);
    dlg.remove();
  };

  async function list() {
    clearTimeout(timer);
    const ticket = ++revision;
    let signature = "";
    body.textContent = "Loading files…";
    dlg.scrollTop = 0;
    error.textContent = "";
    edited = false;
    async function update() {
      if (!active(ticket)) return;
      try {
        const data = await api(path, {cache:"no-store"});
        if (!active(ticket)) return;
        error.textContent = "";
        if (signature !== JSON.stringify(data)) {
          signature = JSON.stringify(data);
          const project = data.project || (task && tpTask()?.project);
          subtitle.textContent = project ? `${project} · ${agentLabel}` : agentLabel;
          const pending = data.reviews.filter(r => r.status === "pending");
          const past = data.reviews.filter(r => r.status !== "pending");
          const row = (r, clickable) => {
            const tag = clickable ? "button" : "div", request = r.kind === "request";
            return `<${tag} class="iso-row">${ic(request ? "download" : "upload")}
              <span class="grow"><small>${request ? "Request a copy" : "Submit to project"}</small>
              <bdi>${esc(r.path)}</bdi>${r.detail ? `<small>${esc(r.detail)}</small>` : ""}</span>
              ${clickable ? ic("chev") : `<span class="tag plain">${esc(r.status)}</span>`}</${tag}>`;
          };
          const delivery = {
            waiting: pending.length ? "Finish all reviews to notify Claude." : "Waiting for Claude to be idle before sending the review results.",
            sent: "Claude was notified of the review results.",
            unknown: "Delivery is unconfirmed. Check Claude’s chat before asking it to continue.",
            expired: "Notification timed out. Ask Claude to check the file decisions and continue."
          }[data.notification];
          const map = data.mapping;
          body.innerHTML = `${map?.active ? `<button class="iso-row iso-manage" data-mapping>${ic("link")}
            <span class="grow"><b>Automatic mapping</b><small>${esc(map.count)} ${map.count === 1 ? "alias" : "aliases"} · ${esc(map.introduced)} ${map.introduced === 1 ? "name" : "names"} from Claude</small></span>
            <span>Manage</span>${ic("chev")}</button>` : ""}
            <b>Awaiting review · ${pending.length}</b>
            ${pending.map(r => row(r, true)).join("") || '<div class="small muted">Claude can request files by project path and submit changes here.</div>'}
            ${delivery ? `<div class="iso-explain" role="status">${esc(delivery)}</div>` : ""}
            <details><summary>Isolated files · ${data.files.length}</summary>
              ${data.files.map(p => `<div class="iso-row">${ic("file")}<bdi>${esc(p)}</bdi></div>`).join("")}</details>
            ${past.length ? `<details><summary>Review history · ${past.length}</summary>${past.map(r => row(r, false)).join("")}</details>` : ""}`;
          const manage = $("[data-mapping]", body);
          if (manage) manage.onclick = () => manageNames();
          $$("button.iso-row:not([data-mapping])", body).forEach((button, i) => button.onclick = () => preview(pending[i]));
        }
      } catch (e) {
        if (active(ticket)) { if (!signature) body.textContent = ""; error.textContent = e.message; }
      }
      if (active(ticket)) timer = setTimeout(update, 3500);
    }
    await update();
  }

  // Both columns are host-only. Display neither the dictionary nor the search query outside this dialog.
  function pairs(rows, introduced) {
    return `<div class="iso-pairs"><div><small>Project</small><small>Claude</small></div>
      ${rows.map(r => `<div><bdi>${esc(introduced ? r.restored : r.original)}</bdi>
        <bdi>${esc(introduced ? r.name : r.alias)}</bdi></div>`).join("")}</div>`;
  }

  async function manageNames(draft = "") {
    clearTimeout(timer);
    const ticket = ++revision, endpoint = path + "/mapping";
    error.textContent = "";
    body.innerHTML = `<div class="iso-crumb"><button class="btn ghost xs">${ic("back")}Files</button>
      <b class="grow">Project names</b><button class="btn ghost xs" data-refresh>Refresh</button></div>
      <small>Isolated chats in this project use the same aliases in messages, files and code. AIHub restores the project names when changes come back.</small>
      <form class="iso-add"><label class="field"><span>Private identifier · 2–128 characters</span>
        <input placeholder="e.g. ExampleClient" autocomplete="off" autocapitalize="off" spellcheck="false"
          title="Start with a letter or underscore. Digits, hyphens and dots are allowed after the first character. Avoid reserved names."
          minlength="2" maxlength="128" required></label>
        <button class="btn primary sm" disabled>Add name</button></form>
      <div role="status">Loading names…</div>
      <label class="field"><input type="search" aria-label="Search project names" autocomplete="off"
        autocapitalize="off" spellcheck="false" placeholder="Search names and aliases"></label>
      <div class="iso-name-list"></div>`;
    dlg.scrollTop = 0;
    const form = $("form", body), input = $("input", form), add = $("button", form);
    const status = $("[role=status]", body), results = $(".iso-name-list", body), search = $("input[type=search]", body);
    input.value = draft;
    let data;
    const render = () => {
      if (!data) return;
      const query = search.value.trim().toLowerCase();
      function section(label, rows, introduced = false) {
        const matches = rows.filter(r => (introduced ? [r.restored, r.name] : [r.original, r.alias])
          .some(value => value.toLowerCase().includes(query)));
        return !matches.length ? "" : `<b>${label} · ${matches.length}</b>${pairs(matches.slice(0, 60), introduced)}
          ${matches.length > 60 ? "<small>Showing the first 60. Narrow your search to see more.</small>" : ""}`;
      }
      results.innerHTML = section("Project aliases", data.entries) + section("Names from Claude", data.introduced, true)
        || (query ? "<small>No matching names.</small>" : "<small>No names yet.</small>");
    };
    $(".iso-crumb button", body).onclick = () => { if (discard()) list(); };
    $("[data-refresh]", body).onclick = () => manageNames(input.value);
    search.oninput = render;
    input.oninput = () => {
      edited = !!input.value.trim();
      add.disabled = !data || !edited;
    };
    form.onsubmit = async e => {
      e.preventDefault();
      if (writing || !active(ticket) || add.disabled) return;
      const name = input.value.trim();
      error.textContent = status.textContent = "";
      writing = body.inert = true;
      try {
        const result = await post(endpoint, {names:[name],revision:data.revision});
        if (!active(ticket)) return;
        data = result;
        input.value = "";
        input.oninput();
        status.textContent = "Name saved for this project.";
        search.value = name;
        render();
      } catch (e) {
        if (active(ticket)) error.textContent = e.message;
      } finally { writing = body.inert = false; }
    };
    try {
      data = await api(endpoint, {cache:"no-store"});
      if (!active(ticket)) return;
      status.textContent = "";
      input.oninput();
      render();
    } catch (e) {
      if (active(ticket)) { status.textContent = ""; error.textContent = e.message; }
    }
  }

  async function preview(item) {
    if (!active(revision) || !/^[a-f0-9]{32}$/.test(item.id) || !["request","submit"].includes(item.kind)) return;
    clearTimeout(timer);
    const ticket = ++revision, url = `${path}/reviews/${item.id}`, request = item.kind === "request";
    dlg.scrollTop = 0;
    body.innerHTML = `<div class="iso-crumb"><button class="btn ghost xs">${ic("back")}Files</button>
      <bdi>${esc(item.path)}</bdi></div><div class="iso-preview">Loading preview…</div>
      <div class="iso-actions"><button class="btn danger-t sm" data-deny>Deny</button></div>`;
    const footer = $(".iso-actions", body), panel = $(".iso-preview", body);
    $(".iso-crumb button", body).onclick = () => { if (discard()) list(); };
    const deny = $("[data-deny]", body);
    error.textContent = "";
    deny.disabled = true;
    let file;
    try {
      file = await api(url, {cache:"no-store"});
      if (!active(ticket)) return;
      if (file.path !== item.path || file.id !== item.id || file.kind !== item.kind ||
          !file.revision || typeof file.content !== "string") throw new Error("This review changed. Return to Files.");
    } catch (e) {
      if (!active(ticket)) return;
      panel.textContent = "";
      error.textContent = e.message;
      // A missing or unreadable file may still be denied.
      if (!e.status || e.message.includes("conflicts with the approved baseline")) return;
      deny.disabled = false;
      deny.onclick = () => decide({action:"deny"});
      return;
    }
    const compare = (title, text, show = false) => `<details ${show ? "open" : ""}><summary>${title}</summary><pre>${esc(text)}</pre></details>`;
    const mapping = file.mapping === true;
    const introduced = file.introduced || [];
    panel.innerHTML = `<div class="iso-explain">${request
      ? (file.has_copy ? "Sharing replaces Claude’s existing copy, including any edits." :
         mapping ? "AIHub maps private names before sharing. Check the Claude preview below." : "Claude will receive the text below as a separate copy.") +
        " Remove private details or keep an excerpt. The project file stays unchanged."
      : file.manual_merge ? "The shared copy was edited. Merge Claude’s changes into the full project file below before approving."
      : file.excerpt ? "Claude edited a shared excerpt. Review the changes in the full project file before saving."
      : "Approving writes the full text below to the project. Check the proposed changes first."}</div>
      ${mapping && !request ? `<div class="iso-mapped"><b>Project names restored</b>
        <small>Claude’s file</small><bdi>${esc(file.mapped_path)}</bdi>
        ${introduced.length ? `<details open><summary>Names from Claude · ${introduced.length}</summary>${pairs(introduced, true)}
          <small>AIHub saves new names that you keep in the approved file.</small></details>` : ""}
        ${compare("Original submission with aliases", file.mapped_content)}</div>` : ""}
      ${file.diff ? compare(file.manual_merge ? "Changes to the shared copy" : "Proposed changes", file.diff, true) : ""}
      ${compare("Project original", file.original)}
      ${request && file.has_copy ? compare("Current private copy", file.working) : ""}
      ${!request ? compare(mapping ? "Restored submission" : "Claude’s submission", file.working) : ""}
      <div class="field"><span class="iso-editor-head"><label for="iso-text">${request ? mapping ? "Copy before mapping" : "Copy to share" : "Full file to write"}</label>
        ${request ? '<button class="btn ghost xs" data-excerpt disabled>Keep selection</button>' : ""}</span>
        <textarea id="iso-text" rows="10" class="mono" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea></div>
      ${mapping && request ? `<div class="iso-mapped" data-mapped>
        <b>Claude preview</b><small>Automatic mapping · This is the copy Claude receives.</small>
        <bdi></bdi><pre></pre><small aria-live="polite"></small><button class="btn ghost xs hidden">Retry preview</button>
        </div>` : ""}
      <details class="field"><summary>Optional instructions for Codex</summary>
        <input maxlength="2000" autocomplete="off" aria-label="Instructions for Codex" placeholder="${request ? "e.g. Only share the public interface" : "e.g. Preserve existing comments"}"></details>
      <div class="iso-prepare"><small>Your local Codex CLI sends ${request ? "the original" : "the original and working copies"} to Codex for a draft. This may use your quota. You still approve the result.</small>
        <button class="btn ghost sm">${ic("codex")}Prepare with Codex</button>
        <button class="btn ghost sm" data-reset>Reset draft</button></div>
      <div role="status"></div>`;
    deny.disabled = false;
    footer.insertAdjacentHTML("beforeend", `<button class="btn primary sm" data-approve>${request ? file.has_copy ? "Replace copy" : "Share copy" : "Write project file"}</button>`);
    const approve = $("[data-approve]", footer), editor = $("textarea", panel), note = $("[role=status]", panel);
    const prepare = $(".iso-prepare button", panel), reset = $("[data-reset]", panel), guidance = $("input", panel);
    const excerpt = $("[data-excerpt]", panel);
    const mapped = $("[data-mapped]", panel);
    editor.value = file.content;
    const initial = editor.value;
    const working = (file.working || "").replace(/\r\n?/g, "\n").trim();
    // Textareas normalize line endings. Map and approve the same bytes.
    const crlf = file.content.includes("\r\n") && !file.content.replace(/\r\n/g, "").includes("\n");
    const payload = () => ({revision:file.revision,
      ...(edited ? {content:crlf ? editor.value.replace(/\n/g, "\r\n") : editor.value} : {})});
    let mappingTicket = 0;
    function refreshMapping() {
      const seq = ++mappingTicket;
      clearTimeout(timer);
      const status = $("[aria-live]", mapped), retry = $("button", mapped);
      const current = () => active(ticket) && seq === mappingTicket;
      const show = result => {
        if (result.revision !== file.revision || typeof result.mapped_content !== "string" ||
            typeof result.mapped_path !== "string") throw new Error("Preview changed. Reopen the file.");
        $("bdi", mapped).textContent = result.mapped_path;
        $("pre", mapped).textContent = result.mapped_content;
        status.textContent = result.mapped_content ? "" : "This copy is empty.";
        approve.disabled = false;
      };
      const failed = e => {
        status.textContent = e.message;
        retry.classList.remove("hidden");
      };
      approve.disabled = true;
      $("bdi", mapped).textContent = $("pre", mapped).textContent = "";
      retry.classList.add("hidden");
      retry.onclick = refreshMapping;
      if (!edited) {
        try { show(file); } catch (e) { failed(e); }
        return;
      }
      status.textContent = "Updating preview…";
      timer = setTimeout(async () => {
        if (!current()) return;
        try {
          const result = await post(url + "/mapped", payload());
          if (current()) show(result);
        } catch (e) { if (current()) failed(e); }
      }, 360);
    }
    if (excerpt) {
      const selection = () => { excerpt.disabled = editor.readOnly || editor.selectionStart === editor.selectionEnd; };
      editor.onselect = editor.onselectionchange = selection;
      excerpt.onclick = () => {
        if (editor.selectionStart === editor.selectionEnd || editor.readOnly) return;
        editor.value = editor.value.slice(editor.selectionStart, editor.selectionEnd);
        editor.focus();
        sync();
      };
    }
    function sync() {
      edited = initial !== editor.value;
      const sameCopy = editor.value.trim() === working;
      approve.disabled = file.manual_merge ? sameCopy || editor.value.trim() === initial.trim() : !!file.excerpt && edited && sameCopy;
      if (!request) approve.textContent = editor.value ? "Write project file" : "Write empty file";
      if (excerpt) excerpt.disabled = editor.selectionStart === editor.selectionEnd;
      reset.disabled = !edited;
      prepare.disabled = edited;
      prepare.title = edited ? "Reset your draft before preparing another one." : "";
      if (mapped) refreshMapping();
    }
    editor.oninput = sync;
    sync();
    reset.onclick = () => { editor.value = initial; note.textContent = ""; sync(); };
    prepare.onclick = async () => {
      if (!active(ticket) || edited || writing || prepare.disabled) return;
      error.textContent = "";
      note.textContent = "Preparing a draft… This may take up to two minutes.";
      guidance.disabled = editor.readOnly = approve.disabled = deny.disabled = prepare.disabled = true;
      if (excerpt) excerpt.disabled = true;
      try {
        const instruction = guidance.value.trim();
        const result = await post(url + "/prepare", {revision:file.revision, ...(instruction ? {instruction} : {})});
        if (!active(ticket)) return;
        if (result.revision !== file.revision || typeof result.content !== "string") throw new Error("Preview changed. Reopen this file.");
        editor.value = result.content;
        note.textContent = result.note || "Draft ready. Check the text before approving.";
      } catch (e) {
        if (active(ticket)) { note.textContent = ""; error.textContent = e.message; }
      } finally {
        guidance.disabled = editor.readOnly = deny.disabled = false;
        sync();
      }
    };
    deny.onclick = () => decide({action:"deny", revision:file.revision});
    approve.onclick = () => decide({action:"approve", ...payload()});
    async function decide(payload) {
      if (writing || !active(ticket)) return;
      writing = body.inert = true;
      error.textContent = "";
      try {
        const result = await post(url, payload);
        if (!active(ticket)) return;
        if (result?.ok !== true) throw new Error("Decision unconfirmed. Check review history.");
        list();
        if (task) pollTaskPage();
        else refresh().catch(() => {});
      } catch (e) {
        if (active(ticket)) error.textContent = e.message;
      } finally { writing = body.inert = false; }
    }
  }
  dlg.showModal();
  list();
}
