"use strict";
/* Network page (#network): the private network the machines and phones are on (graphWAN, optionally EasyTier).
 * Data comes from the hub's /api/network*, which asks the network's onboarding service (network.py). Uses app.js
 * helpers (api, esc, ic, toast) and connect.js (copyText). */

const NET_KIND = { agent: "Computer · graphWAN agent", wireguard: "WireGuard", easytier: "Phone · EasyTier app" };
const NET_OS = [
  ["macos-arm64", "macOS · Apple silicon"], ["macos-amd64", "macOS · Intel"], ["windows-amd64", "Windows · x64"],
  ["linux-amd64", "Linux · x64"], ["linux-arm64", "Linux · ARM64"],
];
const net = { add: "easytier", os: LS.get("aihub.net.os", "macos-arm64"), poll: 0, shown: null };

function pageNetwork() {
  return `<div class="page"><div class="ph"><div><h1>Network</h1>
    <p>The private network your machines and phones are on, and the fastest way for each device to reach the others.</p></div></div>
    <div id="network-page"><p class="muted" role="status">Loading network…</p></div></div>`;
}

async function loadNetwork(root) {
  let d;
  try { d = await api("/api/network"); }
  catch (e) { if (root.isConnected) root.innerHTML = `<div class="card"><div class="card-b"><p class="err">${esc(e.message)}</p></div></div>`; return; }
  if (!root.isConnected) return;
  if (!d.configured) {
    root.innerHTML = state.hub && !state.hub.network ? `<div class="card"><div class="card-b"><p>This AIHub does not run your
      private network's services. If it does (join site, graphWAN controller on this machine), set <code>network = true</code>,
      <code>join_url</code> and <code>network_api</code> in hub.toml and restart the hub.</p></div></div>`
      : `<div class="card"><div class="card-b"><p>No network service is configured. Add <code>network_api</code> (the join
      site's backend on the hub machine, e.g. <code>http://127.0.0.1:8781</code>) to hub.toml and restart the hub.</p>
      ${d.join_url ? `<p><a class="btn ghost sm" href="${esc(d.join_url)}" target="_blank" rel="noopener">${ic("link")}Open the join site</a></p>` : ""}</div></div>`;
    return;
  }
  if (!$("#net-top", root)) {
    root.innerHTML = `<div id="net-top"></div><div id="net-addbox"></div>`;
    renderNetAdd(root, d);
  }
  const top = $("#net-top", root);
  top.innerHTML = netSummary(d) + netDevices(d);
  hydrateIcons(top);
  bindNetDevices(root);
  // Device status lives outside the hub (graphWAN), so the page refreshes itself while it is open.
  clearTimeout(net.poll);
  const again = () => {
    if (!root.isConnected || state.route !== "network") return;
    if (liveBusy() || document.hidden) net.poll = setTimeout(again, 5000);  // never redraw under the user
    else loadNetwork(root);
  };
  net.poll = setTimeout(again, 15000);
}

function netSummary(d) {
  const et = d.easytier || {};
  const online = d.nodes.filter((n) => n.online).length;
  const how = et.enabled
    ? `<p>Phones run the <b>EasyTier app</b>. They reach devices that run EasyTier <b>directly</b>, through NAT traversal, and everything
        else through the relay <b>${esc((et.relays || []).join(", ") || "—")}</b>. Computers run only the graphWAN agent; it starts EasyTier
        by itself and downloads it from the network controller.</p>`
    : `<p>EasyTier is off, so phones connect with WireGuard and all their traffic goes through <b>${esc(d.gateway)}</b>.
        Turn EasyTier on in the graphWAN panel for direct connections.</p>`;
  return `<div class="card"><div class="card-h">${ic("link")}<h2>${esc(d.network.name)}</h2>
      <span class="sub">${esc(d.network.cidr)} · gateway ${esc(d.gateway)} · ${online} of ${d.nodes.length} online</span>
      ${d.join_url ? `<span class="go"></span><a class="btn ghost sm" href="${esc(d.join_url)}" target="_blank" rel="noopener">Join site</a>` : ""}</div>
    <div class="card-b net-how">${how}</div></div>`;
}

function netState(n) {
  if (n.kind === "easytier") return `<span class="badge2 idle" title="Its online state is shown in the EasyTier app">EasyTier app</span>`;
  const on = n.online === null ? "" : n.online ? `<span class="badge2 ok">Online</span>` : `<span class="badge2 bad">Offline</span>`;
  let et = "";
  if (n.easytier) {
    const s = n.easytier_state;
    et = s === "running" ? `<span class="badge2 ok" title="Phones reach this device directly">EasyTier · direct</span>`
      : `<span class="badge2 warn" title="${esc(s ? "easytier-core is " + s : "This agent does not run EasyTier yet (needs the graphWAN build with EasyTier); phones go through the relay")}">EasyTier · ${esc(s || "not running")}</span>`;
  } else if (n.kind === "agent") {
    et = `<span class="badge2 idle" title="Phones reach this device through the relay">via relay</span>`;
  }
  return on + et;
}

function netDevices(d) {
  const rows = d.nodes.map((n) => ({ ...n, icon: n.gateway ? "server" : n.kind === "wireguard" ? "app" : "laptop" }))
    .concat(((d.easytier || {}).clients || []).map((c) => ({ name: c.name, address: c.address, kind: "easytier", icon: "bolt" })))
    .concat((d.pending || []).map((p) => ({ name: p.name, address: "", kind: "pending", icon: "laptop" })));
  return `<div class="card"><div class="card-h">${ic("server")}<h2>Devices</h2><span class="sub">${rows.length}</span></div>
    <div class="card-b net-list">${rows.map((n) => `<div class="net-row">
      <span class="net-ic">${ic(n.icon)}</span>
      <span class="net-nm"><span class="net-title"><b>${esc(n.name)}</b>${n.gateway ? `<span class="badge2 run">gateway</span>` : ""}</span>
        <small>${n.kind === "pending" ? "invited · waiting to enroll" : `${esc(n.address)} · ${esc(NET_KIND[n.kind] || n.kind)}`}</small></span>
      <span class="net-st">${n.kind === "pending" ? "" : netState(n)}</span>
      ${n.kind === "easytier" ? `<button type="button" class="btn ghost xs" data-net-config="${esc(n.name)}">Config</button>` : ""}
    </div>`).join("") || `<p class="muted">No devices yet.</p>`}</div></div>`;
}

function netAdd(d) {
  const et = d.easytier?.enabled;
  if (!et && net.add === "easytier") net.add = "agent";
  return `<div class="card"><div class="card-h">${ic("plus")}<h2>Add a device</h2></div><div class="card-b">
    <div class="seg net-seg">${et ? `<button type="button" data-net-kind="easytier" class="${net.add === "easytier" ? "on" : ""}">${ic("bolt")}<span>Phone (EasyTier)</span></button>` : ""}
      <button type="button" data-net-kind="agent" class="${net.add === "agent" ? "on" : ""}">${ic("laptop")}<span>Computer</span></button></div>
    <div class="net-form">
      <label>Device name<input id="net-name" placeholder="${net.add === "easytier" ? "iphone" : "macbook-air"}" maxlength="63" autocomplete="off" autocapitalize="off" spellcheck="false"></label>
      ${net.add === "agent" ? `<label>System<select id="net-os">${NET_OS.map(([v, l]) => `<option value="${v}" ${v === net.os ? "selected" : ""}>${l}</option>`).join("")}</select></label>` : ""}
      <button type="button" class="btn primary sm" id="net-go">${ic("plus")}Add</button>
    </div>
    <p class="muted small">${net.add === "easytier"
      ? "Install the EasyTier app on the phone, then import the configuration shown below."
      : "Gives a one-time command that installs the graphWAN agent; the device joins the network and appears above when it enrolls."}
      ${d.join_url ? ` WireGuard, BSD and QR codes: <a href="${esc(d.join_url)}" target="_blank" rel="noopener">join site</a>.` : ""}</p>
    <div id="net-result"></div></div></div>`;
}

function renderNetAdd(root, d) {
  const box = $("#net-addbox", root);
  box.innerHTML = netAdd(d);
  hydrateIcons(box);
  $$("[data-net-kind]", box).forEach((b) => (b.onclick = () => { net.add = b.dataset.netKind; renderNetAdd(root, d); }));
  const os = $("#net-os", root);
  if (os) os.onchange = () => { net.os = os.value; LS.set("aihub.net.os", net.os); };
  const go = $("#net-go", root), name = $("#net-name", root);
  name.onkeydown = (e) => { if (e.key === "Enter") go.click(); };
  go.onclick = async () => {
    go.disabled = true;
    try {
      const r = await api("/api/network/devices", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: net.add, name: name.value.trim() }) });
      const out = $("#net-result", root);
      out.innerHTML = net.add === "easytier" ? netEasyTier(r) : netAgent(r, net.os);
      hydrateIcons(out); bindNetResult(out);
      if (net.add === "agent") watchEnroll(out, r.name);
      name.value = "";
    } catch (e) { toast(e.message, true); }
    finally { go.disabled = false; }
  };
}

function bindNetDevices(root) {
  $$("[data-net-config]", root).forEach((b) => (b.onclick = async () => {
    try {
      const out = $("#net-result", root);
      out.innerHTML = netEasyTier(await api("/api/network/easytier?name=" + encodeURIComponent(b.dataset.netConfig)));
      hydrateIcons(out); bindNetResult(out); out.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) { toast(e.message, true); }
  }));
}

function netCode(title, text, file) {
  return `<div class="net-code"><div class="net-code-h"><b>${esc(title)}</b><span class="grow"></span>
      ${file ? `<button type="button" class="btn ghost xs" data-net-dl="${esc(file)}">Download</button>` : ""}
      <button type="button" class="btn ghost xs" data-net-copy>Copy</button></div><pre><code>${esc(text)}</code></pre></div>`;
}
function bindNetResult(out) {
  $$("[data-net-copy]", out).forEach((b) => (b.onclick = () => copyText(b.closest(".net-code").querySelector("code").textContent, b)));
  $$("[data-net-dl]", out).forEach((b) => (b.onclick = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([b.closest(".net-code").querySelector("code").textContent], { type: "text/plain" }));
    a.download = b.dataset.netDl; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }));
}

function netEasyTier(c) {
  const file = (c.name.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 32) || "easytier") + ".toml";
  return `<h3 class="net-h">${ic("bolt")}${esc(c.name)} · EasyTier</h3>
    <dl class="net-fields"><dt>Network name</dt><dd><code>${esc(c.network_name)}</code></dd>
      <dt>Network secret</dt><dd><code>${esc(c.network_secret)}</code></dd>
      <dt>Virtual IPv4</dt><dd><code>${esc(c.ipv4)}</code></dd>
      <dt>Peers</dt><dd>${c.peers.map((p) => `<code>${esc(p)}</code>`).join("<br>") || `<span class="err">No relay address known yet</span>`}</dd>
      <dt>Reaches</dt><dd><code>${esc(c.routes.join(", "))}</code></dd></dl>
    <p class="muted small">In the EasyTier app, import this file (or type the fields above) and connect. The secret is shared by all
      EasyTier devices of this network — keep it private.</p>
    ${netCode(file, c.config, file)}`;
}

function netAgent(r, osArch) {
  const [os, arch] = osArch.split("-");
  const goos = os === "macos" ? "darwin" : os;
  const asset = `graphwan-${r.version}-${goos}-${arch}${os === "windows" ? ".exe" : ""}`;
  const url = r.download_base ? `${r.download_base}/${encodeURIComponent(asset)}`
    : `https://github.com/eWloYW8/GraphWAN/releases/download/${r.version}/${asset}`;
  const cmd = os === "windows"
    ? `$gw = "$env:ProgramFiles\\GraphWAN"; $data = "$env:ProgramData\\GraphWAN\\agent"
New-Item -ItemType Directory -Force -Path $gw | Out-Null
if (Test-Path "$gw\\graphwan.exe") { & "$gw\\graphwan.exe" agent service uninstall 2>&1 | Out-Null; Start-Sleep -Seconds 2 }
Invoke-WebRequest -UseBasicParsing -Uri "${url}" -OutFile "$gw\\graphwan.exe"
$inv = "$env:TEMP\\graphwan-invitation.txt"
Set-Content -Path $inv -NoNewline -Value '${r.invitation}'
& "$gw\\graphwan.exe" agent enroll --name "${r.name}" --data-dir $data --invitation-file $inv
Remove-Item $inv
& "$gw\\graphwan.exe" agent service install --data-dir $data
& "$gw\\graphwan.exe" agent service start`
    : `if [ -x /usr/local/bin/graphwan ]; then sudo /usr/local/bin/graphwan agent service uninstall >/dev/null 2>&1 || true; fi
${os === "macos" ? `sudo launchctl bootout system/graphwan-agent 2>/dev/null; sudo rm -f /Library/LaunchDaemons/graphwan-agent.plist\n` : ""}curl -fL -o /tmp/graphwan "${url}"
sudo mkdir -p /usr/local/bin
sudo install -m 755 /tmp/graphwan /usr/local/bin/graphwan && rm -f /tmp/graphwan
umask 077; cat > /tmp/graphwan-invitation <<'GRAPHWAN_INVITATION'
${r.invitation}
GRAPHWAN_INVITATION
sudo /usr/local/bin/graphwan agent enroll --name "${r.name}" --data-dir /var/lib/graphwan-agent --invitation-file /tmp/graphwan-invitation
rm -f /tmp/graphwan-invitation
sudo /usr/local/bin/graphwan agent service install --data-dir /var/lib/graphwan-agent
sudo /usr/local/bin/graphwan agent service start`;
  return `<h3 class="net-h">${ic("laptop")}${esc(r.name)} · graphWAN agent</h3>
    <p class="muted small">One-time invitation, valid until ${esc(new Date(r.expires_at).toLocaleString())}.
      ${os === "windows" ? "Run in PowerShell as Administrator." : "Paste into a terminal; sudo asks for your password."}</p>
    ${netCode(os === "windows" ? "PowerShell" : "Terminal", cmd)}
    <p class="net-enroll"><span class="badge2 run" id="net-enroll">Waiting for the device to enroll</span></p>`;
}

function watchEnroll(out, name) {
  const tick = async () => {
    const pill = $("#net-enroll", out);
    if (!pill || !pill.isConnected) return;
    try {
      const s = await api("/api/network/agent-status?name=" + encodeURIComponent(name));
      if (s.status === "joined") { pill.className = "badge2 ok"; pill.textContent = `Joined as ${s.address}`; const p = $("#network-page"); if (p) loadNetwork(p); return; }
      if (s.status === "expired") { pill.className = "badge2 bad"; pill.textContent = "Invitation expired — add it again"; return; }
      if (s.status === "enrolled") pill.textContent = "Enrolled — adding to the network";
    } catch { /* keep waiting */ }
    setTimeout(tick, 5000);
  };
  setTimeout(tick, 5000);
}
