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
        const match = !query || (card.dataset.search || card.textContent).toLowerCase().includes(query);
        card.classList.toggle("hidden", !match);
        if (match) count++;
      }
      group.classList.toggle("hidden", !!query && !count);
      $("h2 span", group).textContent = count;
      found += count;
    }
    const suggestions = $("#artifact-suggestions", page);
    if (suggestions) {
      if (query && suggestions.querySelector(".gc:not(.hidden)")) {
        if (!suggestions.open) suggestions.dataset.openedBySearch = "1";
        suggestions.open = true;
      } else if (suggestions.dataset.openedBySearch) {
        suggestions.open = false;
        delete suggestions.dataset.openedBySearch;
      }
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

function artifactCard(file, shared = false, tracked = false) {
  const {name,rel,project,task,mtime,size} = file;
  const path = fileParent(rel);
  const type = name.includes(".") ? name.split(".").pop().toUpperCase().slice(0,12) : "File";
  const title = state.tasks.find(t => t.id === task)?.title || "";
  return `<article class="card gc">
    <button class="library-file" type="button" data-preview="${esc(rel)}" title="${esc(rel)}">
      <span class="gh"><span class="library-type">${esc(type)}</span>
        <span class="library-title"><b>${esc(name)}</b><small>${esc(path)}</small></span></span>
      <span class="foot">${esc(fmtSize(size))} · ${esc(ago(mtime, " ago"))} ${project ? pchip(project) : ""}</span>
    </button><div class="acts${shared ? " shared-actions" : ""}">
      <button class="btn soft sm" data-preview="${esc(rel)}">Preview</button>
      <a class="btn ghost sm" href="${esc(fsUrl(rel))}" download>${ic("download")}Download</a>
      ${state.tracking === false ? "" : tracked ? '<span class="small muted">Tracked</span>' :
        `<button type="button" class="btn ghost sm" data-track-file="${esc(rel)}">${ic("plus")}Track</button>`}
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
  const back = sub ? `<a class="btn ghost sm" href="#${esc(folderRoute(dir.slice(0, dir.lastIndexOf("/"))))}">${ic("back")}Back</a>` :
    `<a class="btn ghost sm" href="#files">${ic("folder")}Browse files</a>`;
  return `<div class="page library" id="artifacts-page" data-folder="${esc(dir)}" data-project="${esc(project)}">
    ${libraryHeading("Artifacts", sub ? esc(dir) : state.tracking === false ? "Open or upload shared files." : "Choose the files to follow as they change.",
      back + `<button class="btn ghost sm" data-act="upload" data-dir="${esc(dir)}">${ic("upload")}Upload</button>`
      + (state.tracking === false ? "" : `<button type="button" class="btn primary sm" id="artifact-add">${ic("plus")}Track file</button>`))}
    <div id="artifact-items">
      ${sub || state.tracking === false ? "" : '<div id="tracked-items"><div class="blank">Loading tracked files…</div></div>'}
      <div id="shared-items"></div>
      ${sub ? "" : `<details class="card" id="artifact-suggestions">
        <summary>${ic("sparkle")}Suggestions <span role="status" class="muted small" id="artifact-status">Checking…</span>${ic("down")}</summary>
        <div class="suggestion-info"><p class="muted">Review filenames and task goals across projects using the Codex quota on this Mac. File contents stay private. Only you choose what to track.</p>
          <button class="btn ghost sm" type="button" id="artifact-review" disabled>Review files</button></div>
        <div id="suggested-items"></div>
      </details>`}
    </div><p class="library-empty blank hidden">No matching files.</p></div>`;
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

async function replaceSharedArtifact(dir, name, file, tracked = false) {
  if (!file) return false;
  const ext = artifactExtension(name);
  if (artifactExtension(file.name) !== ext) {
    toast(ext ? `Choose a ${ext} file.` : "Choose a file without an extension.", true);
    return false;
  }
  const retention = tracked === null ? "Only tracked files with version history may retain earlier copies."
    : tracked ? "Your version policy applies." : "The old version won’t be saved.";
  if (!confirm(`Replace “${name}” with “${file.name}”?\n\nThe link stays the same. ${retention}`)) return false;
  const body = new FormData();
  body.append("file", file, file.name);
  await api("/api/fs/upload?" + new URLSearchParams({path:dir, replace:name}), {method:"POST", body});
  toast(`Replaced ${name}`);
  return true;
}

const trackedEndpoint = "/api/tracked-artifacts";
const artifactPolicies = {
  auto: ["Automatic", "Keep up to 3 versions for files up to 5 MiB. Larger files use the original only."],
  history: ["Keep history", "Keep up to 5 versions for files up to 50 MiB. Larger files use the original only."],
  latest: ["Latest only", "Link to the original file. No copies are saved."]
};

function artifactThumbnail(product) {
  if (product.missing || product.size > 1024 * 1024 ||
      !/\.(?:excalidraw|png|jpe?g|webp|avif)$/i.test(product.rel)) return "";
  return `<button type="button" class="tracked-thumb" data-preview="${esc(product.rel)}"
    aria-label="Preview ${esc(product.title)}">${ic("image")}</button>`;
}

async function loadThumbnail(button) {
  const rel = button.dataset.preview;
  try {
    if (/\.excalidraw$/i.test(rel)) {
      const res = await fetch(freshFileUrl(rel), {cache:"no-store",redirect:"error"});
      if (!res.ok || Number(res.headers.get("content-length")) > 1024 * 1024) {
        res.body?.cancel();
        return;
      }
      const doc = await res.json();
      if (!button.isConnected || !Array.isArray(doc?.elements) || doc.elements.length > 1000) return;
      // The preview renderer creates local vector nodes and ignores embedded URLs.
      const {canvas} = drawingSvg(doc);
      canvas.setAttribute("aria-hidden","true");
      button.replaceChildren(canvas);
    } else {
      const img = new Image();
      img.alt = "";
      img.src = freshFileUrl(rel);
      await img.decode();
      if (button.isConnected) button.replaceChildren(img);
    }
  } catch { /* Keep the icon and the full preview action. */ }
}

function trackedArtifactRow(product, expanded) {
  const {id,title,rel,project,task,revision,size,mtime,missing,policy,versions,stored_bytes} = product;
  const path = esc(rel), search = [title, rel, task, project && projTitle(project)].join(" ");
  const snapshots = versions.map(v => `<a href="${trackedEndpoint}/${encodeURIComponent(id)}/versions/${Number(v.revision)}" download>
    <b>Snapshot ${Number(v.revision)}</b>
    <span>${esc(v.name)}<small>${esc(new Date(v.mtime * 1000).toLocaleString())} · ${esc(fmtSize(v.size))}</small></span>
    ${ic("download")}</a>`).join("");
  const source = `<span class="tracked-info"><b dir="auto">${esc(title)}</b><small title="${path}">${path}</small></span>`;
  const version = versions.some(v=>v.revision === revision) ? "Snapshot" : "Revision";
  return `<article class="gc tracked-row" data-product="${esc(id)}" data-search="${esc(search)}">
    ${artifactThumbnail(product)}
    <div class="tracked-head">
      ${missing ? source : `<button class="tracked-open" type="button" data-preview="${path}" title="Preview ${path}">${source}</button>`}
      <span class="tracked-version">${version} ${Number(revision)}</span>
    </div>
    <div class="tracked-meta">
      ${project ? pchip(project) : ""}${task ? `<a href="${taskPageHash(task)}">${esc(task)}</a>` : ""}
      <span>${esc(fmtSize(size))} · ${esc(ago(mtime, " ago"))}</span>
      <span>${artifactPolicies[policy][0]} · ${esc(fmtSize(stored_bytes))} stored</span>
    </div>
    <div class="tracked-actions">
      ${missing ? '<span class="tracked-warning">Source unavailable</span>' :
        `<button class="btn soft sm" data-preview="${path}">Preview</button>
         <a class="icon-btn" href="${esc(fsUrl(rel))}" download title="Download original" aria-label="Download original">${ic("download")}</a>`}
      <button class="btn ghost sm" data-manage="${esc(id)}">Manage</button>
    </div>
    ${product.notice ? `<small class="tracked-warning">${esc(product.notice)}</small>` : ""}
    ${snapshots ? `<details class="artifact-history" ${expanded ? "open" : ""}>
      <summary>${ic("clock")}${versions.length} saved ${versions.length === 1 ? "version" : "versions"}${ic("down")}</summary>
      ${snapshots}</details>` : ""}
  </article>`;
}

function showTrackedFiles(page, data) {
  const target = $("#tracked-items", page);
  if (!target) return;
  const signature = JSON.stringify([data, page.dataset.project, state.projects.map(p=>p.title)]);
  if (data && target._signature === signature) return;
  target._signature = signature;
  target._thumbs?.disconnect();
  if (!data) {
    target.innerHTML = '<div class="blank" role="alert">Tracked files unavailable. <button class="btn ghost sm">Retry</button></div>';
    $("button", target).onclick = () => page.reloadArtifacts();
    return;
  }
  const project = page.dataset.project;
  const items = data.items.filter(x => !project || !x.project || x.project === project);
  const used = data.stored_bytes ?? data.items.reduce((s,x) => s + x.stored_bytes, 0);
  const expanded = new Set($$(".artifact-history[open]", target).map(el=>el.closest("[data-product]").dataset.product));
  target.innerHTML = `<section class="library-section">
    <h2>Tracking <span>${items.length}</span>${data.limit_bytes ? `<small class="muted">All projects · ${esc(fmtSize(used))} of ${esc(fmtSize(data.limit_bytes))} stored</small>` : ""}</h2>
    <div class="card tracked-list">${items.length ? items.map(x => trackedArtifactRow(x,expanded.has(x.id))).join("") :
      `<div class="tracked-empty">${ic("layers")}<div><strong>No tracked files yet</strong>
        <p>Choose a file or ask an agent to track its output. You can follow any format, including Excalidraw drawings.</p></div></div>`}
    </div></section>`;
  for (const b of $$("[data-manage]",target)) {
    const item = items.find(x => x.id === b.dataset.manage);
    b.onclick = () => openTrackArtifact(item.rel,item);
  }
  target._thumbs = new IntersectionObserver((entries,observer) => {
    for (const entry of entries) if (entry.isIntersecting) {
      observer.unobserve(entry.target);
      loadThumbnail(entry.target);
    }
  });
  for (const b of $$(".tracked-thumb",target)) target._thumbs.observe(b);
}

function bindArtifacts(page, filter) {
  const dir = page.dataset.folder, project = page.dataset.project;
  const list = $("#artifact-items", page), review = $("#artifact-review", page), status = $("#artifact-status", page);
  const suggestions = $("#artifact-suggestions", page);
  let ticket = 0, first = true;
  const replacing = new Set(), tracking = new Set();
  if ($("#artifact-add",page)) $("#artifact-add",page).onclick = () => openTrackArtifact();
  function replaceFile(name) {
    chooseArtifactReplacement(name, async file => {
      if (!page.isConnected || replacing.has(name)) return;
      replacing.add(name);
      updateButtons();
      try {
        const tracked = page.trackedFiles?.some(x => x.rel === dir + "/" + name) ?? null;
        if (await replaceSharedArtifact(dir, name, file, tracked) && page.isConnected) await load();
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
    for (const b of $$("[data-track-file]", list)) {
      const rel = b.dataset.trackFile;
      b.disabled = tracking.has(rel);
      b.onclick = async () => {
        if (tracking.has(rel)) return;
        tracking.add(rel);
        b.disabled = true;
        try {
          const {item} = await post(trackedEndpoint, {rel});
          toast(item.notice || "Tracking " + base(rel));
          if (page.isConnected) await load();
        } catch (e) { toast(e.message, true); }
        finally { tracking.delete(rel); updateButtons(); }
      };
    }
  }
  async function load(manual = false) {
    const request = ++ticket;
    if (manual) {
      review.disabled = true;
      status.textContent = "Requesting a new review…";
    }
    const [folder, index, data] = await Promise.all([
      api("/api/fs?path=" + encodeURIComponent(dir)).catch(() => null),
      !review ? null : (manual ? post("/api/project-artifacts/review", {}) : api("/api/project-artifacts", {cache:"no-store"})).catch(() => null),
      state.tracking === false ? null : api(trackedEndpoint, {cache:"no-store"}).catch(() => null)
    ]);
    if (request !== ticket || !page.isConnected) return;
    page.trackedFiles = data?.items;
    const tracked = new Set((data?.items || []).map(x => x.rel));
    showTrackedFiles(page, data);
    const entries = (folder?.items || []).map(x => {
      const rel = dir + "/" + x.name;
      return x.dir
        ? `<button class="card gc" data-go="${esc(folderRoute(rel))}"><span class="gh">
          ${ic("folder")}<span class="library-title"><b>${esc(x.name)}</b><small>Folder</small></span></span></button>`
        : artifactCard({...x,rel}, true, tracked.has(rel));
    });
    $("#shared-items", page).innerHTML = librarySection("Shared folder", entries, !folder ? "Shared files are unavailable."
      : !review ? "No files in this folder." : "");
    if (review) {
      const projects = (index?.items || []).filter(x => (!project || x.project === project) && !tracked.has(x.rel)).map(x => artifactCard(x));
      review.disabled = index?.status === "reviewing";
      review.textContent = index?.status === "unreviewed" ? "Review files" : "Review again";
      status.textContent = review.disabled ? "Codex is reviewing project files…"
        : index?.status === "unreviewed" ? "Optional review"
        : index?.status !== "ready" ? "Review unavailable. Try again later."
        : `Review complete · ${projects.length} to consider`;
      $("#suggested-items", page).innerHTML = librarySection("Deliverables to consider", projects,
        index?.status === "ready" ? "No new suggestions." : "");
      if (first && projects.length && !data?.items?.length) suggestions.open = true;
    }
    first = false;
    for (const b of $$("[data-preview]", list)) b.onclick = () => previewFile(b.dataset.preview);
    for (const b of $$("[data-go]", list)) b.onclick = () => { location.hash = b.dataset.go; };
    updateButtons();
    filter();
  }
  if (review) review.onclick = () => load(true);
  page.reloadArtifacts = load;
  load();
}

function artifactFilePicker(form, select, product) {
  const panel = $(".track-picker",form), list = $(".track-choices",form);
  const input = form.elements.rel, search = $(".track-search",form);
  let ticket = 0, folder = "", files = [];
  const project = product?.project || state.project;
  const startingFolder = project && project !== GENERAL ? "projects/" + project : "projects";
  const scope = product ? (product.project ? "projects/" + product.project : "artifacts") : "";
  const inside = dir => !scope || dir === scope || dir.startsWith(scope + "/");
  function draw() {
    const query = search.value.trim().toLowerCase();
    list.innerHTML = files.filter(x=>x.name.toLowerCase().includes(query)).map(x=>
      `<button type="button" data-entry="${esc(x.name)}" ${x.dir ? "data-folder" : ""}>
        ${ic(x.dir ? "folder" : "file")}<span>${esc(x.name)}</span>${x.dir ? ic("chev") : `<small>${esc(fmtSize(x.size))}</small>`}</button>`
    ).join("") || `<small>${query ? "No matching files." : "This folder is empty."}</small>`;
    list.scrollTop = 0;
  }
  async function browse(dir) {
    if (!inside(dir)) return;
    panel.hidden = false;
    const request = ++ticket;
    folder = dir;
    const parts = dir.split("/");
    $(".track-folders",form).innerHTML = parts.map((part,i) => {
      const path = parts.slice(0,i+1).join("/");
      return inside(path) ? `<button type="button" data-browse="${esc(path)}">${esc(part)}</button>` : "";
    }).filter(Boolean).join(ic("chev"));
    search.value = "";
    search.disabled = true;
    list.textContent = "Loading…";
    try {
      const result = await api("/api/fs?path=" + encodeURIComponent(dir), {cache:"no-store"});
      if (!panel.isConnected || request !== ticket) return;
      files = result.items;
      search.disabled = false;
      draw();
    } catch {
      if (request === ticket) list.innerHTML = '<small>Could not open this folder. Choose another folder or enter a path.</small>';
    }
  }
  search.oninput = draw;
  search.onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
  panel.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.browse) return browse(b.dataset.browse);
    if (b.dataset.entry) {
      const path = folder + "/" + b.dataset.entry;
      if (b.hasAttribute("data-folder")) return browse(path);
      select(path);
      panel.hidden = true;
    }
  };
  $(".track-browse",form).onclick = () => {
    if (!panel.hidden) { panel.hidden = true; return; }
    const parent = fileParent(input.value);
    browse(/^(projects|artifacts)(\/|$)/.test(parent) && inside(parent) && !parent.split("/").some(p=>p.startsWith("."))
      ? parent : scope || startingFolder);
  };
  if (!input.value) browse(scope || startingFolder);
}

// File previews can open this dialog even when the Artifacts page is not mounted.
async function openTrackArtifact(rel = "", product = null) {
  if (state.tracking === false || $("#track-dialog")) return;
  if (rel && !product) {
    try {
      const {items} = await api(trackedEndpoint, {cache:"no-store"});
      product = items.find(x => x.rel === rel);
    } catch (e) { return toast(e.message,true); }
    if ($("#track-dialog")) return;
  }
  const dialog = document.createElement("dialog");
  dialog.id = "track-dialog";
  dialog.className = "dlg";
  dialog.setAttribute("aria-labelledby","track-title");
  dialog.innerHTML = `<form>
    <h3 id="track-title">${product ? "Manage tracked file" : "Track file"}</h3>
    <div class="field"><label for="track-rel">Source file</label>
      <div class="track-path"><input id="track-rel" name="rel" value="${esc(rel)}" required autocomplete="off" spellcheck="false"
        placeholder="projects/example/drawing.excalidraw"><button class="btn ghost sm track-browse" type="button">Browse</button></div>
      <small class="muted">${product ? "Choose a new source within the same " + (product.project ? "project." : "shared folder.") :
        "Enter a workspace path or browse for a file."}</small>
    </div>
    <div class="track-picker" hidden>
      ${product ? "" : `<div class="track-roots"><button type="button" data-browse="projects">${ic("folder")}Projects</button>
        <button type="button" data-browse="artifacts">${ic("folder")}Shared folder</button></div>`}
      <nav class="track-folders" aria-label="File location"></nav>
      <input class="track-search" type="search" placeholder="Find in this folder" aria-label="Find in this folder">
      <div class="track-choices"></div>
    </div>
    <label class="field"><span>Product name</span><input name="label" maxlength="120" value="${esc(product?.title || "")}"
      placeholder="${esc(base(rel) || "Use the filename")}"></label>
    <label class="field"><span>Version history</span>
      <select name="policy">${Object.entries(artifactPolicies).map(([key,[label]])=>`<option value="${key}">${label}</option>`).join("")}</select>
      <small class="muted" id="track-policy"></small>
    </label>
    <div class="setup-error small" role="alert"></div>
    <menu>${product ? '<button class="btn danger-t sm" type="button" data-stop>Stop tracking</button>' : ""}
      <button class="btn ghost sm" type="button" data-cancel>Cancel</button>
      <button class="btn primary sm" type="submit">${product ? "Save" : "Track file"}</button></menu>
  </form>`;
  document.body.append(dialog);
  const form = $("form",dialog), {rel:source,label,policy} = form.elements;
  const error = $("[role=alert]",form);
  const updateTitle = () => { label.placeholder = base(source.value) || "Use the filename"; };
  source.oninput = updateTitle;
  policy.value = product?.policy || "auto";
  policy.onchange = () => { $("#track-policy",form).textContent = artifactPolicies[policy.value][1]; };
  policy.onchange();
  artifactFilePicker(form, path => { source.value = path; updateTitle(); label.focus(); }, product);
  $("[data-cancel]",form).onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  async function save(remove) {
    error.textContent = "";
    const path = source.value.replace(/^(\.\/|workspace\/)/,"");
    if (!remove && !/^(projects\/[^/]+|artifacts)\/[^/]/.test(path)) {
      error.textContent = "Choose a file in projects/ or artifacts/.";
      source.focus();
      return;
    }
    if (!remove && !product && $("#artifacts-page")?.trackedFiles?.some(x => x.rel === path)) {
      error.textContent = "Already tracked. Choose Manage to edit this product.";
      return;
    }
    if (remove && !confirm(`Stop tracking “${product.title}”? The saved copies will be deleted. The original file will stay in place.`)) return;
    if (!remove && product?.versions.length && policy.value !== product.policy) {
      if (policy.value === "latest" && !confirm("Switch to latest only? All saved copies will be deleted. The original file will stay in place.")) return;
      if (policy.value === "auto" && product.versions.length > 3 && !confirm("Switch to automatic history? Older copies beyond the latest three may be removed.")) return;
    }
    const body = remove ? {id:product.id} : {
      ...(product ? {id:product.id} : {}), rel:path, title:label.value.trim(), policy:policy.value
    };
    const controls = [...form.elements].filter(x=>!x.disabled);
    controls.forEach(x=>x.disabled = true);
    dialog.oncancel = e => e.preventDefault();
    try {
      const result = await post(trackedEndpoint + (remove ? "/remove" : ""),body);
      dialog.close();
      toast(remove ? "Tracking stopped" : result.item?.notice || (product ? "Tracking updated" : "Tracking " + base(path)));
      $("#artifacts-page")?.reloadArtifacts();
      $("#workspace-page")?.reloadFiles();
    } catch (e) {
      error.textContent = e.message;
      controls.forEach(x=>x.disabled = false);
      dialog.oncancel = null;
    }
  }
  if (product) $("[data-stop]",form).onclick = () => save(true);
  form.onsubmit = e => { e.preventDefault(); save(false); };
  dialog.showModal();
}
