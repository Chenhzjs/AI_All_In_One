"use strict";

function pageUsage() {
  if (!state.hub?.token_usage) return '<div class="page"><p class="empty-w">Usage is available on the local Mac hub.</p></div>';
  const route = state.route;
  state.usage?.dispose();
  queueMicrotask(() => {
    const root = $("#usage-page");
    if (root && state.route === route) state.usage = mountUsage(root, route.split("/")[1] || "");
  });
  return `<section id="usage-page" class="page">
    <header class="ph"><div class="grow"><h1>Token usage</h1><p id="usage-meta">Reading local usage records…</p></div>
      <div class="us-tools">
        <select id="usage-range" aria-label="Time range">
          <option value="today">Today</option><option value="7" selected>Last 7 days</option>
          <option value="30">Last 30 days</option><option value="all">All time</option>
          <option value="20">Last 20 requests</option>
        </select>
        <button class="btn ghost sm" id="usage-refresh" aria-label="Refresh usage" title="Refresh usage">${ic("refreshUsage")}</button>
      </div>
    </header>
    <div class="us-filters">${["task","agent","model"].map(name =>
      `<label>${capitalized(name)}<select id="usage-${name}" disabled><option value="">All ${name}s</option></select></label>`).join("")}</div>
    <div id="usage-error" role="alert" hidden></div>
    <div id="usage-empty" class="card" hidden></div>
    <div id="usage-content" hidden>
      <section class="card us-overview">
        <div id="usage-numbers"></div>
        <div id="usage-trend"></div>
      </section>
      <section class="card us-groups">
        <div class="us-table-head"><h2>Breakdown</h2>
          <div class="seg" role="group" aria-label="Group by">
            ${["agent","task","model"].map(name=>`<button type="button" data-group="${name}">${capitalized(name)}</button>`).join("")}
          </div>
        </div>
        <div id="usage-rows"></div>
      </section>
    </div>
    <p id="usage-foot"></p>
  </section>`;
}

function usageTotals(entries) {
  let input = 0, cached = 0, known = 0, output = 0, missingCache = 0, missingOutput = 0;
  for (const {call} of entries) {
    const [, , total, read, generated] = call;
    input += total;
    if (read == null) missingCache++;
    else { cached += read; known += total; }
    if (generated == null) missingOutput++;
    else output += generated;
  }
  const noCache = missingCache === entries.length;
  return {count:entries.length, input, cached:noCache ? null : cached, uncached:noCache ? null : known - cached,
    output:missingOutput === entries.length ? null : output, missingCache, missingOutput, unknown:input - known,
    rate:known > 0 ? 100 * cached / known : null};
}

function usageNumber(n, compact = true) {
  if (n == null) return "—";
  if (compact && n >= 10000) return new Intl.NumberFormat("en-US", {notation:"compact", maximumFractionDigits:2}).format(n);
  return n.toLocaleString("en-US");
}

function usageRate(rate) {
  return rate == null ? "—" : rate.toFixed(2) + "%";
}

function usageNumbers(totals) {
  const metric = (id,label) => `<div><span><i class="us-key us-${id}"></i>${label}</span>
    <strong id="usage-${id}" title="${usageNumber(totals[id],false)}">${usageNumber(totals[id])}</strong></div>`;
  return `<div class="us-rate" title="Cached input divided by input with reported cache counts">
      <div class="us-ring" style="--fill:${totals.rate || 0}%">${ic("usage")}</div>
      <div><span>Cache hit rate</span><strong id="usage-rate">${usageRate(totals.rate)}</strong></div>
    </div>${metric("input","Total input")}${metric("cached","Cached input")}${metric("uncached","Uncached input")}${metric("output","Output")}`;
}

function usageChart(root, rows, range, now) {
  // Local calendar buckets use calendar dates rather than fixed 24-hour offsets.
  const hour = range === "today", single = range === "20";
  const day = new Date(now);
  day.setHours(0,0,0,0);
  const offset = n => { const d = new Date(day); d.setDate(d.getDate() - n); return d; };
  const dateLabel = d => d.toLocaleDateString("en-US", {month:"short",day:"numeric"});
  const timeLabel = d => d.toTimeString().slice(0,8);
  let buckets;
  if (single) {
    buckets = rows.map((r,i) => ({label:`#${i+1}`, title:`${dateLabel(r.date)} · ${timeLabel(r.date)}`, rows:[r]}));
  } else if (hour) {
    buckets = Array.from({length:24},(_,i) => ({label:`${String(i).padStart(2,"0")}:00`,rows:[]}));
    for (const r of rows) buckets[r.date.getHours()].rows.push(r);
  } else {
    const dayIndex = d => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86400000;
    const days = range === "all" ? Math.max(1, dayIndex(now) - dayIndex(rows[0].date) + 1) : Number(range);
    const step = Math.ceil(days / 30);
    buckets = Array.from({length:Math.ceil(days / step)},(_,i) => {
      const start = days - 1 - i * step, end = Math.max(0, start - step + 1);
      const label = dateLabel(offset(start));
      return {label, title:end === start ? label : `${label} – ${dateLabel(offset(end))}`, rows:[]};
    });
    for (const r of rows) buckets[Math.floor((days - 1 - dayIndex(now) + dayIndex(r.date)) / step)]?.rows.push(r);
  }
  const values = buckets.map(b => usageTotals(b.rows));
  const peak = Math.max(1,...values.map(t => t.input + t.output));
  const initial = values.findLastIndex(t=>t.count);
  const detail = i => {
    const b = buckets[i], v = values[i];
    return `${b.title || b.label} · ${usageNumber(v.count)} request${v.count === 1 ? "" : "s"} · ${usageNumber(v.input,false)} in · ${usageNumber(v.output,false)} out · ${usageRate(v.rate)} cached`;
  };
  const every = Math.max(1, Math.ceil(buckets.length / (root.clientWidth < 540 ? 4 : 8)));
  root.innerHTML = `<div class="us-chart-head"><h2>Token activity</h2><span></span></div>
    <div class="us-plot" role="group" aria-label="Tokens by ${single ? "request" : hour ? "hour" : "date"}">
      ${values.map((t,i) => {
        const segments = ["cached","uncached","unknown","output"].map(k => t[k] ?
          `<i class="us-${k}" style="height:${100*t[k]/peak}%"></i>` : "").join("");
        return `<button type="button" aria-label="${esc(detail(i))}" title="${esc(detail(i))}" data-bar="${i}">
          <span class="us-stack">${segments}</span><small>${i%every === 0 ? buckets[i].label : ""}</small></button>`;
      }).join("")}
    </div>`;
  const show = index => {
    for (const bar of $$("[data-bar]",root)) bar.classList.toggle("us-focus", +bar.dataset.bar === index);
    $(".us-chart-head span",root).textContent = index >= 0 ? detail(index) : "";
  };
  for (const bar of $$("[data-bar]",root))
    bar.onpointerenter = bar.onfocus = bar.onclick = () => show(+bar.dataset.bar);
  root.onpointerleave = () => show(initial);
  show(initial);
}

function mountUsage(root, requested) {
  const field = name => $("#usage-" + name,root);
  const range = field("range"), task = field("task"), agent = field("agent"), model = field("model");
  const controller = new AbortController();
  const missing = "__unreported";
  let timer, snapshot, group = "agent", targets, visibleCount = 0;
  const taskName = id => {
    const t = state.tasks.find(t => t.id === id);
    return t ? `${id} · ${t.title}` : id;
  };
  const agentName = s => {
    const provider = AGENTS[s.agent]?.label || s.agent;
    const name = s.role || (s.handle && s.handle !== "@"+s.agent ? s.handle : "");
    return [provider, name, s.session ? s.session.replace(/^tmux:/,"") : s.id.slice(0,6)].filter(Boolean).join(" · ");
  };
  const modelName = (v,provider) => v === missing ? "Not reported" : modelLabel(v, nodeOptions("mac",provider));
  const options = (picker, title, list, value) => {
    const html = [["",title],...list].map(([v,name])=>`<option value="${esc(v)}">${esc(name)}</option>`).join("");
    if (picker.lastOptions !== html) {
      picker.innerHTML = html;
      picker.lastOptions = html;
    }
    picker.value = list.some(([v])=>v === value) ? value : "";
    picker.disabled = !list.length;
  };
  function setFilters() {
    const project = state.project === GENERAL ? "" : state.project;
    const inProject = t => !state.project || t.project === project || t.id === requested;
    const tasks = state.tasks.filter(inProject).map(t=>[t.id,taskName(t.id)]);
    const select = requested || task.value;
    if (select && !tasks.some(([id])=>select === id)) tasks.push([select,taskName(select)]);
    options(task,"All tasks",tasks,select);
    requested = "";
    const ids = new Set(tasks.map(([id])=>id));
    const sessions = snapshot.sessions.filter(s => task.value ? s.tasks.includes(task.value)
      : !state.project || s.tasks.some(id => ids.has(id)));
    options(agent,"All agents",sessions.map(s=>[s.id,agentName(s)]),agent.value);
    targets = sessions.filter(s => !agent.value || s.id === agent.value);
    const models = new Map();
    for (const s of targets) for (const [,m] of s.calls) models.set(m || missing,s.agent);
    options(model,"All models",[...models].map(([m,a]) => [m,modelName(m,a)]),model.value);
  }

  function breakdown(rows) {
    const items = new Map();
    for (const row of rows) {
      const {s, call} = row;
      const id = group === "agent" ? s.id : group === "model" ? call[1] || missing : s.tasks.slice().sort().join(", ");
      if (!items.has(id)) {
        let name, sub, icon = "";
        if (group === "agent") {
          name = agentName(s);
          sub = s.tasks.join(", ") || "Unassigned";
          icon = avatar(s.agent,"sm");
        } else if (group === "task") {
          name = s.tasks.length > 1 ? "Shared" : id || "Unassigned";
          sub = s.tasks.length > 1 ? id : state.tasks.find(t=>t.id === id)?.title;
        } else {
          name = modelName(id,s.agent);
          sub = name !== id && id !== missing ? id : "";
        }
        items.set(id,{id,name,sub,icon,entries:[]});
      }
      items.get(id).entries.push(row);
    }
    for (const b of $$("[data-group]",root)) {
      b.classList.toggle("on",b.dataset.group === group);
      b.setAttribute("aria-pressed",String(b.dataset.group === group));
    }
    const grouped = [...items.values()].map(item=>({...item,...usageTotals(item.entries)})).sort((a,b)=>b.input-a.input);
    const fields = {count:"Requests",input:"Input",cached:"Cached",uncached:"Uncached",output:"Output"};
    field("rows").innerHTML = `<table id="usage-table"><thead><tr>
      <th>${capitalized(group)}</th>${Object.values(fields).map(n=>`<th>${n}</th>`).join("")}<th>Cache hit</th>
      </tr></thead><tbody>${grouped.map(item=>{
        const filterable = item.id && !(group === "task" && item.entries[0].s.tasks.length > 1);
        const label = `${item.icon}<span>${esc(item.name)}${item.sub ? `<small>${esc(item.sub)}</small>` : ""}</span>`;
        return `<tr><th scope="row">${filterable ? `<button type="button" title="Filter by ${esc(item.name)}" data-value="${esc(item.id)}">${label}</button>` : `<div>${label}</div>`}</th>
          ${Object.entries(fields).map(([key,text])=>`<td data-label="${text}" title="${usageNumber(item[key],false)}">${usageNumber(item[key])}</td>`).join("")}
          <td class="us-percent" data-label="Cache hit"><span>${usageRate(item.rate)}</span>
            <i style="--fill:${item.rate || 0}%"></i></td></tr>`;
      }).join("")}</tbody></table>`;
    for (const b of $$("button[data-value]",field("rows"))) b.onclick = () => {
      const picker = field(group);
      if (!Array.from(picker.options).some(o=>o.value === b.dataset.value)) return;
      picker.value = picker.value === b.dataset.value ? "" : b.dataset.value;
      change(picker);
    };
    hydrateIcons(field("rows"));
  }

  function updateStamp() {
    const stamp = new Date(snapshot.as_of*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"});
    field("meta").textContent = `${usageNumber(visibleCount,false)} request${visibleCount === 1 ? "" : "s"} · Updated ${stamp}`;
  }
  function draw() {
    if (!snapshot) return;
    setFilters();
    const now = new Date(snapshot.as_of*1000), from = new Date(now);
    const latest = range.value === "20";
    from.setHours(0,0,0,0);
    if (!latest && range.value !== "all" && range.value !== "today") from.setDate(from.getDate() + 1 - Number(range.value));
    const min = latest || range.value === "all" ? 0 : from.getTime()/1000;
    const rows = [];
    for (const s of targets) {
      for (const call of s.calls) {
        if (call[0] < min || (model.value && (call[1] || missing) !== model.value)) continue;
        rows.push({s,call,date:new Date(call[0]*1000)});
      }
    }
    rows.sort((a,b)=>a.call[0]-b.call[0]);
    if (latest && rows.length > 20) rows.splice(0,rows.length-20);
    const totals = usageTotals(rows);
    visibleCount = rows.length;
    updateStamp();
    field("empty").hidden = !!rows.length;
    field("content").hidden = !rows.length;
    const notes = [];
    if (totals.missingCache) notes.push(`${totals.missingCache} requests did not report cache reads and are excluded from the hit rate and cache split.`);
    if (totals.missingOutput) notes.push(`Output unavailable for ${totals.missingOutput} requests.`);
    if (snapshot.unavailable && !task.value && !agent.value && !state.project)
      notes.push(`No usage data for ${snapshot.unavailable} local session${snapshot.unavailable===1 ? "" : "s"}.`);
    notes.push("Includes open local CLI sessions and conversations assigned to tasks. Shared chats count once, including activity before linking.");
    field("foot").textContent = notes.join(" ");
    if (!rows.length) {
      field("empty").textContent = "No usage records for this selection.";
      return;
    }
    field("numbers").innerHTML = usageNumbers(totals);
    hydrateIcons(field("numbers"));
    usageChart(field("trend"),rows,range.value,now);
    breakdown(rows);
  }

  function change(picker) {
    if (picker === task) {
      const hash = "#usage" + (task.value ? "/" + encodeURIComponent(task.value) : "");
      history.replaceState(history.state, "",hash);
      state.route = decodeURIComponent(hash.slice(1));
    }
    draw();
  }
  for (const picker of [range,task,agent,model]) picker.onchange = () => change(picker);
  for (const b of $$("[data-group]",root)) b.onclick = () => { group = b.dataset.group; draw(); };
  const refresh = field("refresh");
  async function load() {
    if (refresh.disabled || !root.isConnected || controller.signal.aborted) return;
    clearTimeout(timer);
    refresh.disabled = true;
    try {
      const next = await api("/api/usage", {signal:controller.signal});
      if (!root.isConnected || controller.signal.aborted) return;
      const changed = !snapshot || JSON.stringify(next.sessions) !== JSON.stringify(snapshot.sessions)
        || next.unavailable !== snapshot.unavailable || new Date(snapshot.as_of*1000).toDateString() !== new Date(next.as_of*1000).toDateString();
      snapshot = next;
      field("error").hidden = true;
      if (changed) draw();
      else updateStamp();
    } catch {
      if (!snapshot) field("meta").textContent = "Waiting for usage data";
      field("error").hidden = false;
      field("error").textContent = "Could not refresh usage. The next update will retry.";
    } finally {
      refresh.disabled = false;
      if (!controller.signal.aborted && root.isConnected) timer = setTimeout(tick,30000);
    }
  }
  function tick() {
    if (!document.hidden) load();
  }
  document.addEventListener("visibilitychange",tick,{signal:controller.signal});
  refresh.onclick = load;
  load();
  return {dispose() { clearTimeout(timer); controller.abort(); }};
}
