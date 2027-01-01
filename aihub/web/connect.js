"use strict";
/* "Connect a machine" (Setup page): find → choose → install → checks. No agent involved; see provision.py.
 * Also the agent list on each node card: found CLIs with versions, install commands for missing ones, rescan,
 * and revoking the node's own token. Uses app.js helpers (api, post, send, esc, ic, toast). */

function cwDialog(title) {
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog cw";
  dlg.innerHTML = `<form method="dialog"><h3>${esc(title)}</h3><div id="cw-body"></div>
    <p class="err" id="cw-err"></p><div class="tp-card-actions" id="cw-actions"></div></form>`;
  document.body.append(dlg);
  dlg.onclose = () => { clearTimeout(dlg._poll); dlg.remove(); };
  dlg.showModal();
  return dlg;
}

function openConnectWizard() {
  cwFind(cwDialog("Connect a machine"));
}

/* Update a connected node: the same one-time install command, for its IP, name and workspace. The installer keeps
 * its node.toml (presets, options); the check passes when the node reconnects with the hub's code version. */
async function openNodeUpdate(name) {
  let pairing;
  try { pairing = await post(`/api/setup/nodes/${encodeURIComponent(name)}/update`, {}); }
  catch (e) { toast(e.message, true); return; }
  cwInstall(cwDialog(`Update ${name}`), pairing, false);
}

/* The hub runs on plain HTTP over the VPN, where navigator.clipboard does not exist; fall back to execCommand. */
function selectText(el) {
  const range = document.createRange();
  range.selectNodeContents(el);
  const sel = getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}
async function copyText(text, el) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); toast("Copied"); return; }
  } catch { /* fall through */ }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  (el?.closest("dialog") || document.body).append(area);  // inside the modal, or the copy is blocked
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (ok) toast("Copied");
  else { if (el) selectText(el); toast("Press Ctrl+C to copy the selected command", true); }
}

const cwBody = (dlg, html, actions) => {
  $("#cw-body", dlg).innerHTML = html;
  $("#cw-actions", dlg).innerHTML = `<span class="grow"></span>${actions}`;
  $("#cw-err", dlg).textContent = "";
  hydrateIcons(dlg);
};

/* 1. find: every reachable address on the hub's subnet */
async function cwFind(dlg) {
  cwBody(dlg, `<p class="muted small">Looking for machines on your private network…</p><div class="cw-scan"><span class="spin"></span></div>`,
    `<button class="btn ghost sm" value="cancel">Cancel</button>`);
  let data;
  try { data = await api("/api/setup/scan"); }
  catch (e) { $("#cw-err", dlg).textContent = e.message; return; }
  const rows = data.machines.filter((m) => !m.hub);
  // Machines outside the subnet are invisible to the scan: point them at the network's onboarding page first.
  const join = `<details class="cw-join"${rows.length ? "" : " open"}><summary>${ic("link")}Not on the private network yet?</summary>
      ${data.join_url ? `<ol class="small">
        <li>On that machine, open <a href="${esc(data.join_url)}" target="_blank" rel="noopener">${esc(data.join_url.replace(/^https?:\/\//, "").replace(/\/$/, ""))}</a>
          and sign in.</li>
        <li>Pick its platform and run the command shown there (phones: scan the WireGuard QR code).</li>
        <li>When the page says it joined, come back here and press <b>Scan again</b>.</li></ol>
        <a class="btn ghost sm" href="${esc(data.join_url)}" target="_blank" rel="noopener">${ic("link")}Open join page</a>`
      : `<p class="muted small">Connect it to the VPN for <code>${esc(data.subnet)}</code> first, then press <b>Scan again</b>.
          ${state.hub?.network ? "Set <code>join_url</code> in hub.toml to link your network's onboarding page here." : ""}</p>`}</details>`;
  cwBody(dlg, `<p class="muted small">Reachable on <code>${esc(data.subnet)}</code>. Choose the machine to connect;
      it must be online (VPN connected).</p>
    <div class="tp-pick">${rows.map((m) => `<label class="tp-pick-row">
      <input type="radio" name="cw-ip" value="${esc(m.ip)}" data-ssh="${m.ssh ? 1 : ""}">
      <span class="cw-ip">${esc(m.ip)}</span>
      <span class="grow">${m.nodes.length ? `<span class="tag plain">node ${esc(m.nodes.join(", "))}</span>` : ""}</span>
      ${m.ssh ? `<span class="tag plain" title="Accepts SSH">SSH</span>` : ""}</label>`).join("")
      || `<p class="muted">No other machine answered. Check that it is online and on the VPN.</p>`}
      <label class="tp-pick-row"><input type="radio" name="cw-ip" value="other"><span>Other address…</span>
        <input id="cw-other" class="cw-other" placeholder="10.0.0.5"></label></div>${join}`,
    `<button type="button" class="btn ghost sm" id="cw-rescan">Scan again</button>
     <button class="btn ghost sm" value="cancel">Cancel</button><button type="button" class="btn primary sm" id="cw-next">Next</button>`);
  $("#cw-rescan", dlg).onclick = () => cwFind(dlg);
  $("#cw-other", dlg).onfocus = () => { $("input[value=other]", dlg).checked = true; };
  $("#cw-next", dlg).onclick = () => {
    const pick = $("input[name=cw-ip]:checked", dlg);
    const ip = pick?.value === "other" ? $("#cw-other", dlg).value.trim() : pick?.value;
    if (!ip) { $("#cw-err", dlg).textContent = "Choose a machine."; return; }
    cwChoose(dlg, ip, Boolean(pick.dataset.ssh));
  };
}

/* 2. choose: name, platform, workspace mount */
function cwChoose(dlg, ip, ssh) {
  cwBody(dlg, `<p class="muted small">Connecting <b>${esc(ip)}</b>.</p>
    <div class="tp-row"><label class="tp-field"><span>Name</span><input id="cw-name" placeholder="e.g. win-desktop" maxlength="40"></label>
      <label class="tp-field"><span>System</span><select id="cw-platform">
        <option value="wsl">Windows (agents run in WSL)</option><option value="macos">macOS</option><option value="linux">Linux</option></select></label></div>
    <label class="tp-field"><span>Shared workspace on that machine <small class="muted">(optional; where Mountain Duck mounts it)</small></span>
      <input id="cw-ws" placeholder="/mnt/g  (WSL path of G:\\)"></label>`,
    `<button type="button" class="btn ghost sm" id="cw-back">Back</button><button type="button" class="btn primary sm" id="cw-next">Create install link</button>`);
  const hint = { wsl: "/mnt/g  (WSL path of G:\\)", macos: "/Volumes/aihub", linux: "/mnt/aihub" };
  $("#cw-platform", dlg).onchange = (e) => { $("#cw-ws", dlg).placeholder = hint[e.target.value]; };
  $("#cw-back", dlg).onclick = () => cwFind(dlg);
  $("#cw-next", dlg).onclick = async () => {
    try {
      const pairing = await post("/api/setup/pair", { ip, name: $("#cw-name", dlg).value.trim(),
        platform: $("#cw-platform", dlg).value, workspace: $("#cw-ws", dlg).value.trim() });
      cwInstall(dlg, pairing, ssh);
    } catch (e) { $("#cw-err", dlg).textContent = e.message; }
  };
}

/* 3. install: paste the command, or let the hub run it over SSH; 4. checks fill in live */
function cwInstall(dlg, p, ssh) {
  const where = p.platform === "wsl" ? "PowerShell on that Windows machine" : "a terminal on that machine";
  cwBody(dlg, `<div class="cw-step"><b>Run this in ${where}</b>
      <div class="cw-cmd"><code id="cw-cmd">${esc(p.command)}</code><button type="button" class="btn ghost xs" id="cw-copy">Copy</button></div>
      <small class="muted">Works only from ${esc(p.ip)}, for 10 minutes. ${p.update
        ? "It replaces the AIHub node with the current version and restarts it; its settings, agents and running sessions stay."
        : "It installs the AIHub node with its own token and starts it at login."}</small></div>
    <details class="cw-ssh" ${ssh ? "" : ""}><summary>Or install over SSH from the hub${ssh ? "" : " (this machine did not answer on port 22)"}</summary>
      <div class="tp-row"><label class="tp-field"><span>User</span><input id="cw-user"></label>
        <label class="tp-field"><span>Port</span><input id="cw-port" value="22"></label>
        <label class="tp-field"><span>Password <small class="muted">(empty: the hub's SSH key)</small></span><input id="cw-pass" type="password" autocomplete="off"></label></div>
      <button type="button" class="btn ghost sm" id="cw-ssh-go">Install over SSH</button><pre class="cw-log hidden" id="cw-log"></pre></details>
    <div class="cw-checks" id="cw-checks"></div><div id="cw-ws-help"></div>`,
    `<button class="btn ghost sm" value="cancel">Close</button>`);
  $("#cw-copy", dlg).onclick = () => copyText(p.command, $("#cw-cmd", dlg));
  $("#cw-cmd", dlg).onclick = (e) => selectText(e.currentTarget);
  $("#cw-ssh-go", dlg).onclick = async () => {
    try {
      await post(`/api/setup/pair/${encodeURIComponent(p.code)}/ssh`, { user: $("#cw-user", dlg).value.trim(),
        port: Number($("#cw-port", dlg).value) || 22, password: $("#cw-pass", dlg).value });
      $("#cw-pass", dlg).value = "";
    } catch (e) { $("#cw-err", dlg).textContent = e.message; }
  };
  const poll = async () => {
    if (!dlg.isConnected) return;
    try {
      const s = await api(`/api/setup/pair/${encodeURIComponent(p.code)}`);
      $("#cw-checks", dlg).innerHTML = s.steps.map((step) => `<div class="cw-check ${step.status}">
        <span class="mk">${step.status === "pass" ? ic("check") : step.status === "fail" ? ic("x") : '<span class="spin"></span>'}</span>
        <div><b>${esc(step.name)}</b><small class="muted">${esc(step.detail)}</small></div></div>`).join("");
      const ws = s.steps.find((step) => step.name === "Shared workspace");
      const help = $("#cw-ws-help", dlg);
      if (s.node && ws && ws.status !== "pass" && !help.childElementCount) help.innerHTML = workspaceFixHTML(s.node);
      else if (ws?.status === "pass") help.innerHTML = "";
      if (s.ssh) {
        const log = $("#cw-log", dlg);
        log.classList.remove("hidden");
        log.textContent = `[${s.ssh.state}]\n${s.ssh.log}`;
        log.scrollTop = log.scrollHeight;
      }
      if (s.node && !$("#cw-check-again", dlg)) {
        $("#cw-actions", dlg).insertAdjacentHTML("afterbegin", `<button type="button" class="btn ghost sm" id="cw-check-again">Check again</button>
          <button type="button" class="btn ghost sm" id="cw-rescan-agents">Rescan agents</button>`);
        $("#cw-check-again", dlg).onclick = () => post(`/api/setup/nodes/${encodeURIComponent(s.node)}/check`, {}).catch((e) => toast(e.message, true));
        $("#cw-rescan-agents", dlg).onclick = () => post(`/api/nodes/${encodeURIComponent(s.node)}/agents`, {}).catch((e) => toast(e.message, true));
      }
      if (s.steps.every((step) => step.status === "pass") && !dlg._done) {
        dlg._done = true;
        toast(p.update ? `${s.name} is up to date` : `${s.name} is connected`);
        refresh().catch(() => {});
        const page = $("#setup-page");
        if (page) loadMachineSetup(page);
      }
    } catch (e) { $("#cw-err", dlg).textContent = e.message; }
    dlg._poll = setTimeout(poll, 2000);
  };
  poll();
}

/* Agents on a node card: the CLIs the node found, with versions (installing more is in Configure agents). */
function nodeAgentTags(name) {
  const live = state.nodes.find((n) => n.name === name);
  return (live?.agents_found || []).map((a) => `<span class="tag plain" title="${esc(a.path)}">${esc(a.agent)}${a.version
    ? ` <small class="muted">${esc(a.version.replace(/\s*\(.*\)$/, ""))}</small>` : ""}</span>`).join("");
}

document.addEventListener("click", async (event) => {
  const rescan = event.target.closest("[data-node-rescan]"), revoke = event.target.closest("[data-node-revoke]");
  const update = event.target.closest("[data-node-update]"), fix = event.target.closest("[data-ws-toggle]");
  if (fix) fix.closest(".setup-row").querySelector(".setup-fix")?.classList.toggle("hidden");
  if (update) openNodeUpdate(update.dataset.nodeUpdate);
  if (rescan) {
    rescan.disabled = true;
    try { await post(`/api/nodes/${encodeURIComponent(rescan.dataset.nodeRescan)}/agents`, {}); toast("Agents rescanned"); await refresh(); }
    catch (e) { toast(e.message, true); }
    const page = $("#setup-page");
    if (page) loadMachineSetup(page);
  }
  if (revoke && confirm(`Revoke ${revoke.dataset.nodeRevoke}'s token? It disconnects until you connect it again.`)) {
    try {
      const r = await send("DELETE", `/api/setup/nodes/${encodeURIComponent(revoke.dataset.nodeRevoke)}/token`, {});
      toast(r.revoked ? "Token revoked" : "This node uses the hub's main token; change it in its node.toml.", !r.revoked);
    } catch (e) { toast(e.message, true); }
  }
});

/* Fixing a node's shared-workspace path: let it search (marker file), or give the path (Windows paths are fine). */
function workspaceFixHTML(name) {
  return `<div class="cw-ws" data-ws-node="${esc(name)}">
    <div class="cw-ws-row"><button type="button" class="btn primary xs" data-share-mount data-share="workspace" data-node="${esc(name)}">${ic("folder")}Mount it here</button>
      <span class="muted small">AIHub mounts the hub workspace on ${esc(name)} at <code>~/aihub-spaces/workspace</code> and uses it.</span></div>
    <div class="cw-ws-row"><button type="button" class="btn ghost xs" data-ws-find>${ic("search")}Find my own mount</button>
      <span class="muted small">Already mounted it yourself? Searches the usual mount places.</span></div>
    <div class="cw-ws-row"><input data-ws-path placeholder="or type the path, e.g. G:\\ or /mnt/c/Users/me/Mountain Duck/aihub">
      <button type="button" class="btn ghost xs" data-ws-set>Use this path</button></div>
    <div class="cw-ws-out small" data-ws-out></div></div>`;
}

document.addEventListener("click", async (event) => {
  const find = event.target.closest("[data-ws-find]"), set = event.target.closest("[data-ws-set]");
  if (!find && !set) return;
  const box = event.target.closest("[data-ws-node]"), name = box.dataset.wsNode, out = $("[data-ws-out]", box);
  const button = find || set;
  button.disabled = true;
  out.textContent = find ? "Searching…" : "Saving…";
  try {
    const r = find ? await post(`/api/setup/nodes/${encodeURIComponent(name)}/find-workspace`, {})
      : await post(`/api/setup/nodes/${encodeURIComponent(name)}/workspace`, { path: $("[data-ws-path]", box).value.trim() });
    const passed = r.check?.passed || r.check?.checks?.some((c) => c.name === "Workspace access" && c.status === "pass");
    if (r.workspace) out.innerHTML = `${passed ? "✓" : "!"} Using <code>${esc(r.workspace)}</code>${passed ? " — the hub workspace is reachable."
      : " — but the read/write check did not pass; is this the hub's folder?"}`;
    else if (r.windows) out.innerHTML = `It is at <code>${esc(r.windows)}</code> on Windows, but WSL can't see it yet. Run once in WSL, then Find it again:
      <div class="cw-cmd"><code>${esc(r.mount.join("\n"))}</code></div>`;
    else out.textContent = "Not found. Mount the workspace with Mountain Duck (SFTP to the hub), then try again.";
    const page = $("#setup-page");
    if (page && passed) loadMachineSetup(page);
  } catch (e) { out.textContent = e.message; }
  button.disabled = false;
});

/* Configure agents (per machine): connect each agent to AIHub (MCP, needed for agents to see each other's work
 * and call each other), see whether it is signed in, and set the model/effort new sessions start with. */
async function openAgentConfig(node) {
  const dlg = document.createElement("dialog");
  dlg.className = "tp-dialog ac";
  dlg.innerHTML = `<form method="dialog"><h3>Agents on ${esc(node)}</h3><div id="ac-body"><span class="spin"></span></div>
    <p class="err" id="ac-err"></p><div class="tp-card-actions">
    <button type="button" class="btn ghost sm" data-ac-rescan title="Look again for agent CLIs installed on ${esc(node)}">${ic("restore")}Rescan agents</button>
    <span class="grow"></span><button class="btn ghost sm" value="close">Close</button></div></form>`;
  document.body.append(dlg);
  dlg.onclose = () => dlg.remove();
  dlg.showModal();
  const base = `/api/setup/nodes/${encodeURIComponent(node)}`;
  let data;
  const render = (refreshModels) => {
    const presetsOf = (agent) => agent.presets.length ? agent.presets : [];
    const row = (a) => {
      const signed = a.signed_in === true ? `<span class="ok">${ic("check")}signed in</span>`
        : a.signed_in === false ? `<span class="warn">${ic("alert")}not signed in: run <code>${esc(a.agent)}</code> once on ${esc(node)}</span>` : "";
      const checked = Number.isInteger(a.mcp_tools);
      const mcp = a.mcp ? `<span class="ok">${ic("check")}${checked ? `MCP verified · ${a.mcp_tools} tools` : "MCP configured"}</span>`
        : a.mcp_supported ? `<button type="button" class="btn primary xs" data-ac-mcp="${esc(a.agent)}">Connect to AIHub</button>
            <small class="muted">${!a.mcp_url ? "not connected" : checked ? "Check MCP address, credential and tools" : "points at another hub"}</small>`
        : `<small class="muted">add AIHub's MCP server in its own settings</small>`;
      const defaults = presetsOf(a).map((preset) => {
        return `<div class="ac-defaults"><span class="muted small">New sessions${presetsOf(a).length > 1 ? ` (${esc(preset)})` : ""}:</span>
          <select data-ac-model="${esc(preset)}" aria-label="Model"></select>
          <button type="button" class="btn ghost xs" data-ac-save="${esc(preset)}">Save</button></div>`;
      }).join("");
      return `<div class="ac-row"><div class="ac-head"><b>${esc(agentInfo(a).label)}</b><small class="muted">${esc(a.version)}</small>
          <span class="grow"></span><button type="button" class="btn ghost xs danger-t" data-ac-hide="${esc(a.agent)}"
            title="AIHub stops offering ${esc(a.agent)} on ${esc(node)}; the program stays installed">${ic("trash")}Remove</button></div>
        <div class="ac-status">${signed}${mcp}</div>${defaults}</div>`;
    };
    const missing = data.agents.filter((a) => a.mcp_supported && !a.mcp).length;
    const hidden = state.nodes.find((n) => n.name === node)?.hidden_agents || [];
    const have = new Set([...data.agents.map((a) => a.agent), ...hidden]);
    const others = Object.entries(state.nodes.find((n) => n.name === node)?.agents_known || {}).filter(([agent]) => !have.has(agent));
    $("#ac-body", dlg).innerHTML = (data.agents.length ? data.agents.map(row).join("")
      : `<p class="muted">No agent found on ${esc(node)}. Install one there (below), then press Rescan agents.</p>`)
      + (missing > 1 ? `<button type="button" class="btn ghost sm" data-ac-mcp="*">Connect all ${missing} to AIHub</button>` : "")
      + (others.length ? `<details class="cw-missing"><summary class="muted small">Install another agent…</summary>
          ${others.map(([agent, cmd]) => `<div class="cw-cmd"><b>${esc(agent)}</b><code>${esc(cmd)}</code></div>`).join("")}
          <small class="muted">Run it on ${esc(node)}, then press Rescan agents.</small></details>` : "")
      + (hidden.length ? `<p class="small">Removed from AIHub on ${esc(node)}: ${hidden.map((agent) => `<b>${esc(agent)}</b>
          <button type="button" class="btn ghost xs" data-ac-show="${esc(agent)}">Show again</button>`).join(" ")}</p>` : "")
      + `<p class="muted small">Connect adds AIHub to the agent's MCP settings. ${data.agents.some(a => Number.isInteger(a.mcp_tools))
          ? "Verification uses the saved credential to check task and history tools. Check the client’s MCP list before resuming work."
          : "Check the client's MCP list to verify the tools."} Reload MCP appears only for task terminals that missed the configuration. Save drafts and wait for the terminal to be idle before using it.</p>`;
    $$("[data-ac-model]", dlg).forEach((model) => {
      const preset = model.dataset.acModel, row = model.parentElement;
      const draw = (opts, initial) => {
        const effort = $("[data-ac-effort]", row);
        if (!opts.efforts?.length) effort?.remove();
        else if (!effort) model.insertAdjacentHTML("afterend", `<select data-ac-effort="${esc(preset)}" aria-label="Effort"></select>`);
        bindModelOptions(row, model, $("[data-ac-effort]", row), opts, initial, true);
      };
      draw(data.options[preset] || {}, data.defaults[preset] || {});
      bindStartPermissions(row, "ac", node, preset, data.defaults[preset]?.permissions);
      watchModelOptions(row, node, preset, (opts, raw) => {
        // Setup's empty values follow the CLI itself, even if the hub has a saved override.
        data.options[preset] = raw || { ...opts, default_model: opts.cli_default_model ?? opts.default_model,
          default_effort: opts.cli_default_effort ?? opts.default_effort };
        draw(data.options[preset]);
      }, refreshModels);
    });
    hydrateIcons(dlg);
  };
  const load = async (promise) => {
    try {
      const result = await promise;
      const machine = state.nodes.find(n => n.name === node);
      if (result.defaults && machine?.start_permissions) {
        for (const [preset, profile] of Object.entries(machine.start_permissions)) {
          profile.default = result.defaults[preset]?.permissions ?? "";
        }
      }
      if (result.defaults && machine?.codex_start_permissions === true) {
        machine.codex_default_permissions = result.defaults.codex?.permissions || "";
      }
      if (!dlg.open) return false;
      const opening = !data;
      data = { ...data, ...result };
      render(opening);
      return true;
    }
    catch (e) { $("#ac-err", dlg).textContent = e.message; }
  };
  await load(api(`${base}/agents`));
  dlg.addEventListener("click", async (e) => {
    const mcp = e.target.closest("[data-ac-mcp]"), save = e.target.closest("[data-ac-save]");
    const hide = e.target.closest("[data-ac-hide]"), show = e.target.closest("[data-ac-show]");
    if ((hide && confirm(`Remove ${hide.dataset.acHide} from AIHub on ${node}? AIHub stops offering it there (tasks, Add agent); `
        + "the program stays installed and running sessions keep going. You can show it again here.")) || show) {
      const agent = (hide || show).dataset.acHide || (hide || show).dataset.acShow;
      try {
        await post(`${base}/agents/${encodeURIComponent(agent)}/hidden`, { hidden: Boolean(hide) });
        await refresh();
        await load(api(`${base}/agents`));
        toast(hide ? `${agent} removed from ${node}` : `${agent} is back on ${node}`);
      } catch (err) { $("#ac-err", dlg).textContent = err.message; }
      return;
    }
    if (e.target.closest("[data-ac-rescan]")) {
      await load(post(`/api/nodes/${encodeURIComponent(node)}/agents`, {}).then(() => refresh()).then(() => api(`${base}/agents`)));
      toast("Agents rescanned");
      const page = $("#setup-page");
      if (page) loadMachineSetup(page);
    }
    if (mcp) {
      mcp.disabled = true;
      const which = mcp.dataset.acMcp === "*" ? data.agents.filter((a) => a.mcp_supported && !a.mcp).map((a) => a.agent) : [mcp.dataset.acMcp];
      for (const agent of which) await load(post(`${base}/agents/${encodeURIComponent(agent)}/mcp`, {}));
    }
    if (save) {
      const preset = save.dataset.acSave;
      const model = $(`[data-ac-model="${CSS.escape(preset)}"]`, dlg)?.value || "", effort = $(`[data-ac-effort="${CSS.escape(preset)}"]`, dlg)?.value || "";
      const row = save.closest(".ac-defaults"), speed = fastOption(row);
      if (!await load(post(`${base}/presets/${encodeURIComponent(preset)}/defaults`,
          { model, effort, ...speed, ...startPermissionsOption(row) }))) return;
      const fast = speed.fast == null ? "" : speed.fast ? ", Fast on" : ", Fast off";
      toast(`New ${preset} sessions on ${node}: ${model ? modelLabel(model, data.options[preset]) : "agent's default model"}${effort ? ", " + effortLabel(effort) : ""}${fast}`);
    }
  });
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-node-configure]");
  if (button) openAgentConfig(button.dataset.nodeConfigure);
});
