"use strict";
/* Shared spaces (Setup page): a folder on one machine, mounted on the machines you choose. The owner shares it and
 * the others mount it at ~/aihub/<space> (see shares.py / shares_node.py). Uses app.js helpers. */

const SHARE_STATE = {
  serving: ["ok", "Shared"], mounted: ["ok", "Mounted"], synced: ["ok", "Synced"], syncing: ["busy", "Syncing…"],
  working: ["busy", "Working…"],
  waiting: ["idle", "Waiting"], blocked: ["warn", "Not reachable"], error: ["warn", "Problem"], off: ["idle", ""],
};

async function loadShares(card) {
  if (!card) return;
  let data;
  try { data = await api("/api/shares"); }
  catch (e) { card.innerHTML = `<div class="card-b"><p class="err">${esc(e.message)}</p></div>`; return; }
  if (!card.isConnected) return;
  const states = data.spaces.flatMap((s) => Object.values(s.status).map((st) => st.state));
  const busy = states.some((st) => st === "working" || st === "syncing");
  const syncing = data.spaces.some((s) => Object.values(s.modes || {}).includes("sync"));
  card.innerHTML = `<div class="card-h">${ic("folder")}<h2>Shared spaces</h2>
      <span class="sub hide-phone">a folder on one machine, used on others at <code>~/aihub-spaces/&lt;space&gt;</code>:
        Mount = live, nothing stored there · Sync = a local copy, fast and works offline</span>
      <div class="go"><button class="btn primary xs" type="button" data-share-new>${ic("plus")}New space</button></div></div>
    <div class="card-b setup-stack">${data.spaces.map((space) => shareRow(space, data.nodes)).join("")
      || `<p class="small muted">No shared space yet. The hub workspace appears here once the hub's own node is online.</p>`}</div>`;
  hydrateIcons(card);
  card._nodes = data.nodes;
  clearTimeout(card._poll);
  // Progress bars while working; synced spaces sync on their machine every 10 s, so their state is read again slowly.
  if (busy || syncing) card._poll = setTimeout(() => loadShares(card), busy ? 1000 : 5000);
}

function shareRow(space, nodes) {
  const ownerStatus = space.status[space.owner] || {};
  const [tone, label] = SHARE_STATE[ownerStatus.state] || SHARE_STATE.off;
  const others = nodes.filter((n) => n.name !== space.owner);
  const menu = space.id === "workspace" ? "" : moreMenu(setupMenuItem(`data-share-remove="${esc(space.id)}"`, "trash", "Remove space",
    "Stop sharing and unmount it everywhere; the folder and its files stay", true), `More for ${space.name}`);
  return `<div class="setup-row share">
    <div class="setup-row-top"><div><strong>${esc(space.name)}</strong>
      <span class="sub muted">on ${esc(space.owner)}</span><code class="share-path">${esc(space.path)}</code></div>
      <span class="share-st"><span class="pill ${tone}" title="${esc(ownerStatus.detail || "")}">${esc(label)}</span>${menu}</span></div>
    ${ownerStatus.state === "working" ? shareProgress(ownerStatus.progress || { label: "Starting the share on " + space.owner, done: 0, total: 0 }) : ""}
    ${ownerStatus.detail && ownerStatus.state !== "serving" ? `<div class="small warn-t">${esc(ownerStatus.detail)}</div>` : ""}
    ${ownerStatus.state === "blocked" && ownerStatus.firewall ? `<div class="small">Windows Firewall blocks it. Run once in
      <b>PowerShell as administrator</b> on ${esc(space.owner)}:<div class="cw-cmd"><code>${esc(ownerStatus.firewall)}</code>
      <button type="button" class="btn ghost xs" data-share-copy="${esc(ownerStatus.firewall)}">Copy</button></div></div>` : ""}
    <div class="share-nodes">${others.map((n) => shareCell(space, n)).join("") || `<span class="small muted">No other machine yet.</span>`}</div></div>`;
}

/* A transfer the node reports: a bar with MB done/total (or a moving bar while the size is unknown). */
function shareProgress(p) {
  if (!p) return "";
  const mb = (n) => (n / 1048576).toFixed(n < 10485760 ? 1 : 0);
  const pct = p.total ? Math.min(100, Math.round((p.done / p.total) * 100)) : null;
  return `<div class="share-progress"><span class="small">${esc(p.label)}${p.total ? ` · ${mb(p.done)} / ${mb(p.total)} MB` : p.done ? ` · ${mb(p.done)} MB` : ""}</span>
    <span class="bar${pct === null ? " indeterminate" : ""}"><i style="width:${pct === null ? 30 : pct}%"></i></span></div>`;
}

function shareCell(space, node) {
  const st = space.status[node.name] || { state: "off" };
  const [tone, label] = SHARE_STATE[st.state] || SHARE_STATE.off;
  const ref = `data-share="${esc(space.id)}" data-node="${esc(node.name)}"`;
  const mode = (space.modes || {})[node.name] || "mount";
  let action = "";
  if (st.state === "off") action = node.supported
    ? `<button class="btn ghost xs" type="button" data-share-mount data-mode="mount" ${ref} title="Live: ${esc(node.name)} reads and writes the owner's files directly; nothing is stored there">Mount</button>
       <button class="btn ghost xs" type="button" data-share-mount data-mode="sync" ${ref} title="A local copy on ${esc(node.name)}, synced both ways every 10 s: fast for code and git, works while the owner is offline">Sync</button>`
    : `<span class="small muted">${node.online ? "update node first" : "offline"}</span>`;
  else if (st.state !== "working") action = `${st.state === "error" ? `<button class="btn ghost xs" type="button" data-share-mount data-mode="${mode}" ${ref}>Retry</button>` : ""}
    <button class="btn ghost xs" type="button" data-share-unmount ${ref} title="${mode === "sync" ? `Stop syncing; the local copy stays on ${esc(node.name)}` : `Unmount from ${esc(node.name)}`}">${mode === "sync" ? "Stop sync" : "Unmount"}</button>`;
  const where = `<code>~/aihub-spaces/${esc(space.id)}</code>`;
  const info = st.state === "mounted" ? where
    : st.state === "synced" ? `${where} · ${st.synced_at ? `synced ${esc(ago(st.synced_at, " ago"))}` : "synced"}`
    : esc(st.detail || "");
  return `<div class="share-cell"><b>${esc(node.name)}</b>
    ${label ? `<span class="pill ${tone}">${esc(label)}</span>` : ""}
    <span class="grow small muted" title="${esc(st.detail || st.path || "")}">${info}</span>${action}
    ${st.state === "working" || st.state === "syncing" ? shareProgress(st.progress || { label: (st.state === "syncing" ? "Syncing on " : "Waiting for ") + node.name, done: 0, total: 0 })
      : st.progress ? shareProgress(st.progress) : ""}</div>`;
}

/* New space: pick the machine, browse to the folder, name it. */
function openNewShare(card) {
  const nodes = (card?._nodes || []).filter((n) => n.supported);
  if (!nodes.length) return toast("No machine can share folders yet: nodes must be online and up to date.", true);
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog cw";
  dlg.innerHTML = `<form method="dialog"><h3>New shared space</h3>
    <label class="tp-field"><span>Machine that has the folder</span><select id="ns-node">${nodes.map((n) =>
      `<option>${esc(n.name)}</option>`).join("")}</select></label>
    <div class="ns-browser"><div class="ns-roots" id="ns-roots"></div><div class="ns-path" id="ns-path"></div>
      <div class="ns-dirs" id="ns-dirs"><span class="spin"></span></div></div>
    <label class="tp-field"><span>Name</span><input id="ns-name" maxlength="60" placeholder="e.g. papers"></label>
    <p class="err" id="ns-err"></p>
    <div class="tp-card-actions"><span class="grow"></span><button class="btn ghost sm" value="cancel">Cancel</button>
      <button type="button" class="btn primary sm" id="ns-go" disabled>Share this folder</button></div></form>`;
  document.body.append(dlg);
  dlg.onclose = () => dlg.remove();
  dlg.showModal();
  let current = "";
  const browse = async (path) => {
    const node = $("#ns-node", dlg).value;
    $("#ns-err", dlg).textContent = "";
    try {
      let d = await api(`/api/nodes/${encodeURIComponent(node)}/dirs?path=${encodeURIComponent(path)}`);
      if (!d.path && d.roots.length) d = await api(`/api/nodes/${encodeURIComponent(node)}/dirs?path=${encodeURIComponent(d.roots[0].path)}`);
      current = d.path;
      $("#ns-roots", dlg).innerHTML = d.roots.map((r) => `<button type="button" class="btn ghost xs" data-ns-go="${esc(r.path)}">${esc(r.label)}</button>`).join("");
      $("#ns-path", dlg).innerHTML = d.path ? `${d.parent ? `<button type="button" class="btn ghost xs" data-ns-go="${esc(d.parent)}" title="Up">..</button>` : ""}
        <code>${esc(d.shown || d.path)}</code>` : `<span class="muted small">Choose a starting place.</span>`;
      $("#ns-dirs", dlg).innerHTML = d.path ? (d.dirs.map((x) => `<button type="button" class="ns-dir" data-ns-go="${esc(d.path.replace(/\/$/, "") + "/" + x)}">${ic("folder")}${esc(x)}</button>`).join("")
        || `<span class="muted small">No subfolders.</span>`) : "";
      hydrateIcons(dlg);
      const name = $("#ns-name", dlg);
      if (d.path && (!name.value || name.dataset.auto)) { name.value = d.path.split("/").filter(Boolean).pop() || ""; name.dataset.auto = "1"; }
      $("#ns-go", dlg).disabled = !d.path;
    } catch (e) { $("#ns-err", dlg).textContent = e.message; }
  };
  $("#ns-name", dlg).oninput = (e) => { delete e.target.dataset.auto; };
  $("#ns-node", dlg).onchange = () => browse("");
  dlg.addEventListener("click", (e) => {
    const go = e.target.closest("[data-ns-go]");
    if (go) browse(go.dataset.nsGo);
  });
  $("#ns-go", dlg).onclick = async () => {
    $("#ns-go", dlg).disabled = true;
    try {
      await post("/api/shares", { name: $("#ns-name", dlg).value.trim(), owner: $("#ns-node", dlg).value, path: current });
      dlg.close();
      toast("Shared");
      loadShares(card);
    } catch (e) { $("#ns-err", dlg).textContent = e.message; $("#ns-go", dlg).disabled = false; }
  };
  browse("");
}

document.addEventListener("click", async (event) => {
  const card = event.target.closest("#shares-card") || $("#shares-card");
  const t = event.target;
  if (t.closest("[data-share-new]")) return openNewShare(card);
  const copy = t.closest("[data-share-copy]");
  if (copy) return copyText(copy.dataset.shareCopy, copy.previousElementSibling);
  const mount = t.closest("[data-share-mount]"), unmount = t.closest("[data-share-unmount]"), remove = t.closest("[data-share-remove]");
  const button = mount || unmount;
  try {
    if (button) {
      button.disabled = true;
      const url = `/api/shares/${encodeURIComponent(button.dataset.share)}/mounts/${encodeURIComponent(button.dataset.node)}`;
      const request = mount ? post(url, { mode: mount.dataset.mode || "mount" }) : send("DELETE", url, {});
      setTimeout(() => loadShares(card), 300);  // shows "Working…" while the node mounts
      await request;
    } else if (remove && confirm("Remove this space? It is unmounted everywhere; the folder and its files stay on its machine.")) {
      await send("DELETE", `/api/shares/${encodeURIComponent(remove.dataset.shareRemove)}`, {});
    } else return;
  } catch (e) { toast(e.message, true); }
  loadShares(card);
});
