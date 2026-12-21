"use strict";

// Preserve local filters across a live refresh. Never store note contents in browser storage.
const libraryQueries = new Map();
function libraryHeading(title, description, action) {
  return `<div class="ph"><div><h1>${title}</h1><p>${description}</p></div><div class="acts">
    <label class="hsearch">${ic("search")}<input type="search" placeholder="Search ${title.toLowerCase()}…"
      aria-label="Filter ${title.toLowerCase()}" value="${esc(libraryQueries.get(state.route) || "")}"></label>
    ${action}</div></div>`;
}

function librarySection(title, items, empty) {
  if (!items.length && !empty) return "";
  return `<section class="library-section"><h2>${title} <span>${items.length}</span></h2>
    ${items.length ? `<div class="grid-cards">${items.join("")}</div>` : `<div class="blank">${empty}</div>`}</section>`;
}

function bindLibrary(page) {
  if (page.id === "memory-page") return bindMemory(page);
  const search = $("input[type=search]", page);
  const filter = () => {
    const query = search.value.trim().toLowerCase();
    libraryQueries.set(state.route, search.value);
    let found = 0;
    for (const group of $$(".library-section", page)) {
      let count = 0;
      for (const card of $$(".gc", group)) {
        const match = !query || card.textContent.toLowerCase().includes(query);
        card.classList.toggle("hidden", !match);
        if (match) count++;
      }
      group.classList.toggle("hidden", !!query && !count);
      $("h2 span", group).textContent = count;
      found += count;
    }
    $(".library-empty", page).classList.toggle("hidden", !query || !!found);
  };
  search.oninput = filter;
  bindArtifacts(page, filter);
}

const memoryKinds = {
  preference:"Preference", decision:"Decision", constraint:"Constraint", lesson:"Lesson", solution:"Solution"
};
function memoryKind(m) {
  return Object.hasOwn(memoryKinds, m.kind) ? memoryKinds[m.kind] : memoryKinds.preference;
}
function memoryChange(m) {
  return m.status === "pending" && m.replaces ? (m.retire ? "Retire" : "Update") : "";
}
function memoryTarget(item, records) {
  if (item.stale) return null;
  return records.find(m => m.id === item.replaces && m.project === item.project && m.status === "active");
}
function memoryKindOptions() {
  return Object.entries(memoryKinds).map(([id,label]) => `<option value="${id}">${label}</option>`).join("");
}

// Keep the controls mounted on live refresh so typing, scope and scroll position survive.
function pageMemory() {
  const project = state.project;
  const page = $("#memory-page");
  if (liveRedrawing && page?.dataset.project === project) {
    page.reloadMemories();
    return;
  }
  return `<div class="page library" id="memory-page" data-project="${esc(project)}">
    ${libraryHeading("Memory",
      "Agents look up memories as needed. New entries take effect immediately. Edit or forget them at any time.",
      `<button type="button" class="btn primary sm" id="memory-add">${ic("plus")}Add memory</button>`)}
    <div class="mem-toolbar"><select id="memory-scope" aria-label="Filter by scope">
      <option value="*">All scopes</option>${memoryOptions("", project)}</select>
      <select id="memory-kind" aria-label="Filter by type"><option value="*">All types</option>${memoryKindOptions()}</select>
      <span class="small muted" role="status"></span></div>
    <div id="memory-items"><div class="blank">Loading memories…</div></div>
    <details id="memory-notes"><summary>Shared notes <span class="muted"></span></summary>
      <p class="muted">These workspace files are separate from the memories agents can search.</p>
      <div></div><button class="btn ghost sm" data-act="newnote">${ic("plus")}New note</button>
    </details></div>`;
}

function memoryOptions(extra = "", selected = state.project) {
  const projects = state.projects.filter(p => !selected || p.slug === selected);
  const choices = [["", "Global · all projects"], ...projects.map(p => [p.slug, p.title])];
  if (extra && !choices.some(([slug]) => slug === extra)) choices.push([extra, projTitle(extra)]);
  return choices.map(([slug, title]) => `<option value="${esc(slug)}">${esc(title)}</option>`).join("");
}

function bindMemory(page) {
  const search = $('input[type="search"]', page), filter = $("#memory-scope", page), type = $("#memory-kind", page);
  const list = $("#memory-items", page), status = $('[role="status"]', page);
  let records = [], ticket = 0;
  const sources = {manual:"Added by you", explicit:"You asked to remember", observed:"From your messages", agent:"Saved by an agent"};
  const source = m => m.source === "observed" && m.count > 1 ? "Repeated preference" : sources[m.source] || "";
  const selected = page.dataset.project;
  const inScope = m => !m.project || !selected || m.project === selected;
  const row = m => {
    const pending = m.status === "pending";
    const change = memoryChange(m), stale = change && !memoryTarget(m, records);
    const scope = m.project ? pchip(m.project) : pending ? '<span class="pchip">Global</span>' : "";
    const task = m.task && state.tasks.find(t => t.id === m.task && t.context_sharing !== "off" &&
      (!selected || (t.project || GENERAL) === selected));
    return `<article class="mem-row" data-memory="${esc(m.id)}">
      <div><p dir="auto">${esc(m.text)}</p>
        <div class="mem-meta">${scope}<span>${memoryKind(m)}</span><span>${esc(source(m))}</span>
        ${task ? `<a href="${taskPageHash(task.id)}">${esc(task.id)}</a>` : ""}
        <time>${esc(ago(m.updated, " ago"))}</time>
        ${!pending && m.isolated ? `<span class="mem-granted">${ic("shield")}Isolated access</span>` : ""}</div>
        ${stale ? '<small class="mem-stale">The original memory changed. Dismiss this outdated suggestion.</small>' : ""}</div>
      <div class="acts">
        ${pending && !stale ? `<button type="button" class="btn soft sm" data-memory-action="${change ? "review" : "approve"}">${change ? m.retire ? "Review retirement" : "Review update" : "Approve"}</button>` : ""}
        ${!stale && !m.retire ? '<button type="button" class="btn ghost sm" data-memory-action="edit">Edit</button>' : ""}
        <button type="button" class="btn danger-t sm" data-memory-action="forget">${pending ? "Dismiss" : "Forget"}</button>
      </div></article>`;
  };
  function draw() {
    const q = search.value.trim().toLowerCase();
    libraryQueries.set(state.route, search.value);
    const matches = records.filter(m => (filter.value === "*" || filter.value === m.project)
      && (type.value === "*" || type.value === (m.kind || "preference"))
      && [m.text, m.project ? projTitle(m.project) : "Global", m.task, source(m), memoryKind(m)].join(" ").toLowerCase().includes(q));
    const section = (scope, label, hint) => {
      const pending = scope === "pending";
      const items = matches.filter(m => pending ? m.status === "pending" : m.status === "active" && !!m.project === (scope === "project"));
      return items.length ? `<section class="library-section" data-scope="${scope}" data-status="${pending ? "pending" : "active"}">
        <h2>${label} <span>${items.length}</span></h2><p class="muted">${hint}</p>
        <div class="card">${items.map(row).join("")}</div></section>` : "";
    };
    status.textContent = matches.length === records.length ? "" : `${matches.length} of ${records.length}`;
    list.innerHTML = section("pending", "Needs review", "Earlier suggestions still need your approval.")
      + section("global", "Global memory", "Available across all projects.")
      + section("project", "Project memory", "Available only to agents working in the matching project.")
      || (records.length ? '<div class="blank">No matching memories.</div>' :
        `<div class="card mem-empty">${ic("brain")}<h2>No memories yet.</h2>
          <p>Add a memory here or start a chat message with one of these phrases.</p>
          <div><span>Global</span><code>记住全局：…</code><span>Project</span><code>记住本项目：…</code></div></div>`);
  }
  function notes() {
    const saved = state.memory.filter(x => /\.(md|txt)$/i.test(x.name)).sort((a,b) => b.mtime - a.mtime);
    $("#memory-notes summary span", page).textContent = saved.length;
    const box = $("#memory-notes div", page);
    box.innerHTML = saved.map(x => `<button class="btn ghost sm" type="button" data-note="${esc(x.name)}">${ic("file")}${esc(x.name)}</button>`).join("");
    for (const button of $$("[data-note]", box)) button.onclick = () => previewFile("memory/" + button.dataset.note);
  }
  async function load() {
    notes();
    const request = ++ticket;
    try {
      const {items} = await api("/api/memories", {cache:"no-store"});
      if (request !== ticket || !page.isConnected) return;
      records = items.filter(inScope).sort((a,b) => b.updated - a.updated);
      draw();
    } catch (e) {
      if (request !== ticket || !page.isConnected) return;
      status.textContent = "";
      list.innerHTML = `<div class="blank" role="alert">${esc(e.message)} <button class="btn ghost sm">Retry</button></div>`;
      $("button", list).onclick = load;
    }
  }
  page.reloadMemories = load;
  search.oninput = filter.onchange = type.onchange = draw;
  $("#memory-add", page).onclick = () => {
    const scope = filter.value === "*" ? selected : filter.value;
    memoryDialog(page, null, "add", scope === GENERAL ? "" : scope);
  };
  list.onclick = async e => {
    const b = e.target.closest("[data-memory-action]");
    if (!b) return;
    const item = records.find(m => m.id === b.closest("[data-memory]").dataset.memory);
    if (!item) return;
    if (b.dataset.memoryAction !== "approve") return memoryDialog(page, item, b.dataset.memoryAction, item.project, records);
    b.disabled = true;
    try {
      await send("PATCH", "/api/memories/" + encodeURIComponent(item.id), {status:"active"});
      await load();
    } catch (error) { toast(error.message, true); b.disabled = false; }
  };
  load();
}

function memoryReview(item, target) {
  if (!target) return '<p class="mem-stale">The original memory changed or was removed. Dismiss this suggestion.</p>';
  const preview = (label, m) => `<div class="mem-preview"><small>${label} · ${memoryKind(m)}</small><p dir="auto">${esc(m.text)}</p></div>`;
  return `<p class="muted small">${item.project ? "Project · " + esc(projTitle(item.project)) : "Global · all projects"}</p>
    ${preview("Current", target)}
    ${item.retire ? '<p class="muted small">This memory will no longer appear in agent searches. Existing messages will stay in place.</p>' :
      preview("Proposed", item) + (target.isolated ? '<p class="muted small">Approving this update removes isolated access. You can grant it again after review.</p>' : "")}`;
}

function memoryDialog(page, item, action, scope, records = []) {
  if ($("dialog[open]", page)) return;
  const dialog = document.createElement("dialog");
  dialog.className = "dlg mem-dialog";
  dialog.setAttribute("aria-labelledby", "memory-dialog-title");
  const remove = action === "forget", pending = item?.status === "pending";
  const review = action === "review" && item && memoryChange(item);
  const target = review && memoryTarget(item, records);
  const label = remove ? pending ? "Dismiss" : "Forget" : review ? item.retire ? "Retire" : "Approve update" : "Save";
  const title = remove ? pending ? "Dismiss suggestion?" : "Forget memory?" :
    review ? item.retire ? "Retire memory?" : "Review update" : item ? "Edit memory" : "Add memory";
  const content = review ? memoryReview(item, target) : remove ? `<p dir="auto">${esc(item.text)}</p><p class="muted small">${pending
    ? "Only this suggestion will be removed." : "This memory will no longer appear in agent searches. Existing messages will stay in place."}</p>`
    : `<label class="field"><span>Memory</span><textarea rows="3" maxlength="240" required autofocus name="text"
        placeholder="Enter a preference, project decision or lesson">${esc(item?.text || "")}</textarea></label>
       <div class="mem-fields">
         <label class="field"><span>Scope</span><select name="project" ${item?.replaces ? "disabled" : ""}>${memoryOptions(scope, page.dataset.project)}</select></label>
         <label class="field"><span>Type</span><select name="kind">${memoryKindOptions()}</select></label>
       </div>
       ${pending ? '<p class="muted small">You’ll still need to approve this suggestion after editing.</p>' :
         `<label class="mem-isolation"><input type="checkbox" name="isolated" ${item?.isolated ? "checked" : ""}>
            <span>Allow isolated agents to read this memory
              <small>They can request a sanitized copy within this scope. After an edit, grant isolated access again if needed.</small>
            </span></label>`}`;
  dialog.innerHTML = `<form><h3 id="memory-dialog-title">${title}</h3>${content}
    <div class="setup-error small" role="alert"></div>
    <menu><button class="btn ghost" type="button">Cancel</button>
      ${review && !target ? "" : `<button type="submit" class="btn ${remove || review && item.retire ? "danger-t" : "primary"}">${label}</button>`}
    </menu></form>`;
  page.append(dialog);
  const form = $("form", dialog), error = $("[role=alert]", dialog);
  const fields = form.elements;
  if (!remove && !review) {
    fields.project.value = scope;
    fields.kind.value = item?.kind || $("#memory-kind", page)?.value || "preference";
    if (!fields.kind.value) fields.kind.value = "preference";
    if (fields.isolated) {
      const resetGrant = () => { fields.isolated.checked = false; };
      fields.text.oninput = fields.project.onchange = fields.kind.onchange = resetGrant;
    }
  }
  $("button", dialog).onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  form.onsubmit = async e => {
    e.preventDefault();
    if (review && !target) return;
    const body = remove ? undefined : review ? {status:"active"} :
      {text:fields.text.value.trim().replace(/[\r\n]+/g," "), project:fields.project.value, kind:fields.kind.value};
    if (!remove && !review && !body.text) { error.textContent = "Enter a memory."; return; }
    if (fields.isolated) body.isolated = fields.isolated.checked;
    const url = "/api/memories" + (item ? "/" + encodeURIComponent(item.id) : "");
    const controls = Array.from(fields).filter(c => !c.disabled);
    for (const control of controls) control.disabled = true;
    dialog.oncancel = e => e.preventDefault();
    try {
      await send(remove ? "DELETE" : item ? "PATCH" : "POST", url, body);
      dialog.close();
      if (page.isConnected) page.reloadMemories();
    } catch (err) {
      error.textContent = err.message;
      for (const control of controls) control.disabled = false;
      dialog.oncancel = null;
    }
  };
  dialog.showModal();
}

function artifactCard(file, shared = false) {
  const {name,rel,project,task,mtime,size} = file;
  const path = fileParent(rel);
  const type = name.includes(".") ? name.split(".").pop().toUpperCase().slice(0,8) : "File";
  const title = state.tasks.find(t => t.id === task)?.title || "";
  return `<article class="card gc">
    <button class="library-file" type="button" data-preview="${esc(rel)}" title="${esc(rel)}">
      <span class="gh"><span class="library-type">${esc(type)}</span>
        <span class="library-title"><b>${esc(name)}</b><small>${esc(path)}</small></span></span>
      <span class="foot">${esc(fmtSize(size))} · ${esc(ago(mtime, " ago"))} ${project ? pchip(project) : ""}</span>
    </button><div class="acts${shared ? " shared-actions" : ""}">
      <button class="btn soft sm" data-preview="${esc(rel)}">Preview</button>
      <a class="btn ghost sm" href="${esc(fsUrl(rel))}" download>${ic("download")}Download</a>
      ${shared ? `<button class="btn ghost sm" type="button" data-replace="${esc(name)}">Replace</button>` : ""}
      ${task ? `<a href="${taskPageHash(task)}" title="${esc(title)}" class="library-task">${esc(task)}</a>` : ""}
    </div></article>`;
}

function pageArtifacts() {
  const project = state.project;
  const sub = state.route.slice("artifacts".length + 1), dir = "artifacts" + (sub ? "/" + sub : "");
  const page = $("#artifacts-page");
  if (liveRedrawing && page?.dataset.folder === dir && page.dataset.project === project) {
    page.reloadArtifacts();
    return;
  }
  const back = sub ? `<a class="btn ghost sm" href="#artifacts${sub.includes("/") ? "/" + esc(sub.slice(0,sub.lastIndexOf("/"))) : ""}">${ic("back")}Back</a>` : "";
  return `<div class="page library" id="artifacts-page" data-folder="${esc(dir)}" data-project="${esc(project)}">
    ${libraryHeading("Artifacts", sub ? esc(dir) : "Open finished work or upload a file to the shared folder.",
      back + `<button class="btn primary sm" data-act="upload" data-dir="${esc(dir)}">${ic("upload")}Upload</button>`)}
    ${sub ? "" : `<div class="card">
      <div class="card-h"><span role="status" id="artifact-status">Checking deliverables…</span>
        <button class="btn ghost sm go" type="button" id="artifact-review" disabled>Review again</button></div>
      <div class="card-b muted small">Codex checks filenames and task goals across projects using the Codex quota on this Mac. It doesn’t read file contents or delete files.</div>
    </div>`}
    <div id="artifact-items"></div><p class="library-empty blank hidden">No matching files.</p></div>`;
}

const artifactExtension = filename => filename.match(/\.[^.]+$/)?.[0].toLowerCase() || "";

function chooseArtifactReplacement(name, onFile) {
  const input = document.createElement("input");
  input.type = "file";
  const ext = artifactExtension(name);
  if (ext) input.accept = ext;
  input.onchange = () => { if (input.files[0]) onFile(input.files[0]); };
  input.click();
}

async function replaceSharedArtifact(dir, name, file) {
  if (!file) return false;
  const ext = artifactExtension(name);
  if (artifactExtension(file.name) !== ext) {
    toast(ext ? `Choose a ${ext} file.` : "Choose a file without an extension.", true);
    return false;
  }
  if (!confirm(`Replace “${name}” with “${file.name}”?\n\nThe link stays the same. The old version won’t be saved.`)) return false;
  const body = new FormData();
  body.append("file", file, file.name);
  await api("/api/fs/upload?" + new URLSearchParams({path:dir, replace:name}), {method:"POST", body});
  toast(`Replaced ${name}`);
  return true;
}

function bindArtifacts(page, filter) {
  const dir = page.dataset.folder, project = page.dataset.project;
  const list = $("#artifact-items", page), review = $("#artifact-review", page), status = $("#artifact-status", page);
  let ticket = 0;
  const replacing = new Set();
  function replaceFile(name) {
    chooseArtifactReplacement(name, async file => {
      if (!page.isConnected || replacing.has(name)) return;
      replacing.add(name);
      updateButtons();
      try {
        if (await replaceSharedArtifact(dir, name, file) && page.isConnected) await load();
      } catch (e) { toast(e.message, true); }
      finally { replacing.delete(name); updateButtons(); }
    });
  }
  function updateButtons() {
    for (const b of $$("[data-replace]", list)) {
      b.disabled = replacing.has(b.dataset.replace);
      b.textContent = b.disabled ? "Replacing…" : "Replace";
      b.onclick = () => replaceFile(b.dataset.replace);
    }
  }
  async function load(manual = false) {
    const request = ++ticket;
    if (manual) {
      review.disabled = true;
      status.textContent = "Requesting a new review…";
    }
    const [folder, index] = await Promise.all([
      api("/api/fs?path=" + encodeURIComponent(dir)).catch(() => null),
      !review ? null : (manual ? post("/api/project-artifacts/review", {}) : api("/api/project-artifacts", {cache:"no-store"})).catch(() => null)
    ]);
    if (request !== ticket || !page.isConnected) return;
    const entries = (folder?.items || []).map(x => x.dir
      ? `<button class="card gc" data-go="${esc(folderRoute(dir + "/" + x.name))}"><span class="gh">
          ${ic("folder")}<span class="library-title"><b>${esc(x.name)}</b><small>Folder</small></span></span></button>`
      : artifactCard({...x,rel:dir + "/" + x.name}, true));
    const projects = (index?.items || []).filter(x => !project || x.project === project).map(x => artifactCard(x));
    if (review) {
      review.disabled = index?.status === "reviewing";
      status.textContent = review.disabled ? "Codex is reviewing project files…"
        : index?.status !== "ready" ? "Review unavailable. Try again later."
        : !project && Number.isInteger(index.total) ? `Review complete · ${projects.length} of ${index.total} files selected`
        : "Review complete";
    }
    list.innerHTML = librarySection("Shared folder", entries, !folder ? "Shared files are unavailable."
      : !review ? "No files in this folder." : "")
      + librarySection("Deliverables", projects, index?.status === "ready" ? "No finished deliverables found." : "");
    for (const b of $$("[data-preview]", list)) b.onclick = () => previewFile(b.dataset.preview);
    for (const b of $$("[data-go]", list)) b.onclick = () => { location.hash = b.dataset.go; };
    updateButtons();
    filter();
  }
  if (review) review.onclick = () => load(true);
  page.reloadArtifacts = load;
  load();
}
