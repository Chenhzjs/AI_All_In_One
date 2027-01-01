"use strict";

// Derive the diagram from the same scoped messages and delivery records as the task chat.
function conversationFlow(task, members, pages, routes, discussion, notes) {
  const shared = task.context_sharing !== "off", tid = task.id;
  const you = {id:"you", name:"You"}, table = {id:"roundtable", name:"Discuss"};
  const rows = [], people = new Map(), used = new Set(), seen = new Map();
  const bare = s => String(s || "").replace(/^@/, "");
  const norm = s => bare(s).toLowerCase();
  const add = row => {
    used.add(row.from.id);
    if (row.to) used.add(row.to.id);
    rows.push(row);
  };
  const byId = id => people.get(`member:${id}`);
  function person(id, handle, agent, member = null) {
    const key = id ? `member:${id}` : `label:${agent || ""}:${String(handle || "").toLowerCase()}`;
    if (!people.has(key)) {
      // A former member can still appear in an exchange or discussion.
      if (!member && id && handle) member = {id,handle:"@" + bare(handle),agent};
      const name = member ? memberDisplay(member) : handle || agent || "Agent";
      people.set(key, {id:key, name, agent, member});
    }
    return people.get(key);
  }
  for (const m of members) person(m.id,m.handle,m.agent,m);
  function named(handle) {
    // Several members may share a default label. Prefer an exact task address.
    const matches = field => members.filter(m => m[field] && norm(handle) === norm(m[field]));
    const exact = matches("handle"), found = exact.length ? exact : matches("default_label");
    return found.length === 1 ? byId(found[0].id) : person(null,"@" + bare(handle));
  }
  // Route metadata uses the original sender/recipient even after the reply travels back.
  const exchanges = new Map((shared ? routes : []).filter(x => !x.task || x.task === tid).map(x => [x.id,x]));
  function excerpt(text) {
    return String(text || "").replace(/\s*\[AIHub (?:task context:|task status|relay|memory)[\s\S]*/,"")
      .replace(/(?:Return address\s+)?task:T-\d+:@\S+:[a-f0-9]{12,}/ig,"")
      .replace(/先用 read_member\(id="T-\d+",member="msg:[a-f0-9]+"\).*/g,"Indexed message")
      .replace(/^\*Task brief\*\s*/,"").replace(/^\s*#{1,6}\s+/,"").replace(/\*\*|`/g,"")
      .replace(/\s+/g," ").trim().slice(0,180);
  }
  const stamp = msg => taskTimelineTime(msg.ts) ?? 0;
  for (const m of members) {
    const page = pages.get(m.id), who = byId(m.id);
    if (!page?.messages || !(m.readable || page.saved)) continue;
    let turn = null;
    for (const [i,msg] of page.messages.entries()) {
      const raw = msg.text || "", key = `${m.id}:${(page.first || 0)+i}`;
      const origin = {key, ts:stamp(msg), anchor:key};
      if (msg.role === "user") {
        const previous = turn;
        turn = {kind:"skip"};
        const relay = TP_RELAY_HEADER.exec(raw);
        if (relay) {
          if (!shared || relay[2] !== tid) continue;
          const id = raw.split(" ",3)[2], x = exchanges.get(id), reply = relay[1] === "reply";
          const author = reply ? x?.recipient_id : x?.sender_id;
          const dest = reply ? x?.sender_id : x?.recipient_id;
          if (dest && dest !== m.id) continue;
          if (x && (norm(reply ? x.to : x.from) !== norm(relay[4]) || norm(reply ? x.from : x.to) !== norm(relay[5]))) continue;
          const from = author ? person(author,relay[4],reply ? x.recipient_agent : x.sender_agent) : named(relay[4]);
          const route = `${id}:${relay[1]}`;
          if (!seen.has(route)) {
            const event = {...origin, key:route, kind:relay[1], from, to:who, pair:id,
              text:excerpt(tpUserText(raw)), exchange:x};
            seen.set(route,event);
            add(event);
          }
          // A forwarded reply is also in the answering agent's own transcript.
          // Resume the recipient's outer turn if it was still working on one.
          turn = reply ? previous : {kind:"delegated", event:seen.get(route)};
          if (msg.relay_guidance) {
            add({...origin, key:key + ":guidance", kind:"direct", from:you, to:who,
              text:excerpt(msg.relay_guidance), guidance:true});
            if (reply) turn = {kind:"direct",to:you};
          }
          continue;
        }
        const round = TP_DISCUSS_HEADER.exec(raw);
        if (round) {
          if (shared && round[2] === tid && (!discussion || !raw.startsWith(`[AIHub discussion ${discussion.id}-`)))
            turn = {kind:"discussion", to:table};
          continue;
        }
        const brief = /^\[AIHub task (T-\d+)\]/.exec(raw);
        const context = /\[AIHub task context: (T-\d+)\]/.exec(raw);
        if ((brief && brief[1] !== tid) || (context && context[1] !== tid)) continue;
        const delegated = brief && /\[AIHub task context: T-\d+\] @?([^\s|]+) \| @?([^\s|]+) 委派\s*(?:\n|$)/.exec(raw);
        if (delegated) {
          if (shared) {
            add({...origin,kind:"question",from:named(delegated[2]),to:who,text:excerpt(tpUserText(raw)) || "New assignment"});
            turn = {kind:"child"};
          }
          continue;
        }
        if (/^You are taking over a task that .+ was working on \(on machine /.test(raw)) continue;
        const guidance = /^\[AIHub guidance /.test(raw);
        if (!brief && !guidance && /^\[AIHub /.test(raw)) {
          if (shared && /^\[AIHub call /.test(raw)) {
            add({...origin,kind:"question",from:person(null,"Another agent"),to:who,text:excerpt(raw.split("\n").slice(1).join("\n"))});
          }
          continue;
        }
        const text = excerpt(tpUserText(raw));
        if (brief && !text && !shared) continue;
        const start = brief && !text;
        const event = {...origin,kind:start ? "start" : "direct", from:start ? person(null,"Task") : you,
          to:who, text:text || (start ? task.title : "Attachment"), guidance};
        add(event);
        turn = start ? null : {kind:"direct",to:you};
      } else if (msg.role === "assistant" && msg.phase !== "commentary" && raw.trim()) {
        if (turn?.kind === "skip") continue;
        const text = excerpt(tpMessageBody(msg));
        if (!text) continue;
        if (turn?.kind === "delegated") {
          // Keep an anchor for the original answer. The recorded delivery, not
          // the presence of this text, determines whether a reply made it back.
          turn.event.answer = {...origin,text};
          continue;
        }
        const kind = turn?.kind === "discussion" ? "discussion" : turn?.kind === "direct" ? "answer" : "update";
        add({...origin, kind, from:who, to:turn?.to, text});
      }
    }
  }
  for (const x of exchanges.values()) {
    const question = seen.get(x.id+":question"), reply = seen.get(x.id+":reply");
    const from = question?.from || reply?.to || person(x.sender_id,x.from,x.sender_agent);
    const to = question?.to || reply?.from || person(x.recipient_id,x.to,x.recipient_agent);
    if (!question) add({key:x.id+":question",kind:"question",ts:taskTimelineTime(x.created),from,to,
      text:"View assignment", pair:x.id,exchange:x});
    if (!reply && x.status === "delivered") {
      add({...question?.answer,key:x.id+":reply",kind:"reply",ts:taskTimelineTime(x.updated),from:to,to:from,
        text:question?.answer?.text || "View reply", pair:x.id,exchange:x});
    }
  }
  if (shared) {
    for (const note of notes) {
      if (note.task !== tid || !/^handoffs\/[^/]+\.md$/.test(note.rel)) continue;
      // A handoff note has provider names, not member IDs. Never bind a note
      // to an arbitrary session when multiple agents use the same provider.
      const provider = side => {
        const p = person(null,agentInfo(note[side]).label,note[side]);
        p.providerOnly = true;
        return p;
      };
      add({key:note.rel, kind:"handoff",from:provider("from"),to:provider("to"),ts:taskTimelineTime(note.mtime),
        text:excerpt(note.note || note.title) || "Open note",note});
    }
    for (const [i,msg] of (discussion?.messages || []).entries()) {
      if (msg.context) continue;
      const author = discussion.members?.find(p => p.id === msg.author);
      const from = msg.author === "user" ? you : author && person(author.id,author.handle,author.agent,author);
      if (from) add({key:`round:${discussion.id}:${i}`,kind:"discussion",from,to:table,
        ts:stamp(msg),text:excerpt(msg.text) || "Attachment",round:true});
    }
  }
  const lanes = [you,...people.values(),table].filter(p => used.has(p.id));
  const names = new Map();
  for (const p of lanes) {
    const group = p.name.toLowerCase();
    if (!names.has(group)) names.set(group,[]);
    names.get(group).push(p);
  }
  for (const group of names.values()) {
    const duplicates = group.filter(p => !p.providerOnly);
    if (duplicates.length > 1) duplicates.forEach((p,i) => {
      p.suffix = ` · #${i+1}`;
      p.name += p.suffix;
    });
  }
  // Equal timestamps keep each member's transcript order.
  rows.sort((a,b) => a.ts-b.ts);
  return {rows, lanes};
}

function mountConversationFlow(task, timeline = null) {
  const prefix = timeline ? "s" : "tp";
  const panel = $("#"+prefix+"-flow"), toggle = $("#"+prefix+"-flow-toggle"), chat = $(timeline ? "#chat" : "#tp-chat");
  toggle.classList.remove("hidden");
  const getTask = () => timeline ? sessionTask() : tpTask();
  let members = [], pages = new Map();
  const wide = matchMedia("(min-width: 1210px)");
  const key = "aihub.flow:" + task.id;
  let preference = LS.get(key,"auto"), routes = [], discussion = null, data = null;
  let mode = "all", focus = "", signature = "", selected = "", visible = [], lanes = [];
  let opened = false, loading = false, latest = "";
  const container = panel.parentElement;
  const side = $("#"+prefix+"-btw");
  toggle.innerHTML = `<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <rect x="3" y="4" width="18" height="16" rx="3"/><path d="M13 4v16M16 9h2m-2 3h2m-2 3h2"/></svg>`;
  panel.innerHTML = `<header class="flow-head"><strong>Conversation flow</strong><span class="flow-count"></span>
      <button type="button" class="icon-btn sm" title="Hide flow" aria-label="Hide conversation flow" id="${prefix}-flow-close">${ic("x")}</button></header>
    <div class="flow-tabs" role="group" aria-label="Show messages">
      <button type="button" data-mode="all">All</button><button type="button" data-mode="mine">With you</button>
      <button type="button" data-mode="team">Delegations</button></div>
    <div class="flow-lanes" role="group" aria-label="Filter by participant"></div>
    <div class="flow-filter" hidden></div>
    <div class="flow-list" tabindex="0" role="region" aria-label="Conversation events"></div>
    <button type="button" hidden class="flow-latest btn soft sm">${ic("down")}Latest</button>`;
  const list = $(".flow-list",panel), heads = $(".flow-lanes",panel), chip = $(".flow-filter",panel);
  const down = $(".flow-latest",panel), close = $("#"+prefix+"-flow-close",panel);
  const label = {direct:"Message",answer:"Answer",start:"Task brief",question:"Assignment",reply:"Reply",
    discussion:"Discuss",handoff:"Handoff",update:"Update"};
  const clock = new Intl.DateTimeFormat([], {hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  const date = new Intl.DateTimeFormat([], {month:"short",day:"numeric"});
  function controls() {
    // The temporary side question borrows the column without changing flow preferences.
    panel.hidden = !opened || !!(side && !side.hidden);
    toggle.setAttribute("aria-expanded",String(!panel.hidden));
    container.classList.toggle("flow-overlay",!panel.hidden && !wide.matches);
  }
  function show(value,remember=false) {
    if (remember && wide.matches) LS.set(key, preference = value ? "open" : "closed");
    if (opened === value) return;
    const restore = preserveChat(chat);
    opened = value;
    controls();
    if (value) {
      draw();
      list.scrollTop = list.scrollHeight;
      if (!wide.matches) close.focus({preventScroll:true});
    }
    restore();
    if (!value && panel.contains(document.activeElement)) toggle.focus({preventScroll:true});
  }
  function responsive() {
    show(wide.matches && (preference === "open" || preference === "auto" && !!data?.rows.length));
    controls();
  }
  const collapse = () => { show(false,true); toggle.focus({preventScroll:true}); };
  const syncSide = () => { controls(); draw(); };
  side?.addEventListener("side-visibility",syncSide);
  toggle.onclick = () => {
    const reveal = panel.hidden;
    if (side && !side.hidden) $("[data-btw-close]",side).click();
    show(reveal,true);
  };
  close.onclick = collapse;
  const escape = e => {
    if (!panel.hidden && e.key === "Escape" && !$("dialog[open]") && (panel.contains(e.target) || !wide.matches)) {
      e.preventDefault();
      collapse();
    }
  };
  const outside = e => {
    if (!panel.hidden && !wide.matches && !panel.contains(e.target) && !toggle.contains(e.target) && !$("dialog[open]")) collapse();
  };
  document.addEventListener("keydown",escape);
  document.addEventListener("pointerdown",outside);
  wide.addEventListener("change",responsive);
  const atEnd = () => list.scrollHeight-list.scrollTop-list.clientHeight < 5;
  function latestButton() { down.hidden = atEnd(); }
  list.onscroll = latestButton;
  down.onclick = () => { list.scrollTop = list.scrollHeight; latestButton(); };
  function changeFilter(next,who) {
    mode = next;
    focus = who;
    signature = "";
    draw(true);
  }
  for (const b of $$("[data-mode]",panel)) b.onclick = () => changeFilter(b.dataset.mode,"");
  heads.onclick = e => {
    const b = e.target.closest("[data-lane]");
    if (b) changeFilter(mode,focus === b.dataset.lane ? "" : b.dataset.lane);
  };
  chip.onclick = () => changeFilter(mode,"");
  const colors = new Map([["you","var(--accent)"],["roundtable","#8996a9"]]);
  const palette = ["#159d88","#9b65db","#e18336","#5182c9","#ce5286","#72a149","#96796a"];
  function colorOf(p) {
    if (!colors.has(p.id)) colors.set(p.id, palette[(colors.size-2) % palette.length]);
    return colors.get(p.id);
  }
  const nameHtml = p => p.member ? memberMarkup(p.member) + esc(p.suffix || "") : esc(p.name);
  function lane(p) {
    const face = p.member ? taskAgentAvatar(p.member) : p.agent ? avatar(p.agent,"sm")
      : `<span class="avatar sm" style="--c:var(--accent)">${ic(p.id === "you" ? "user" : p.id === "roundtable" ? "discuss" : "layers")}</span>`;
    const name = [p.name,p.member?.agent && memberTerminal(p.member),
      p.providerOnly && "Handoff notes only · no session ID"].filter(Boolean);
    return `<button type="button" data-lane="${esc(p.id)}" style="--track:${colorOf(p)}" title="${esc([...new Set(name)].join(" · "))}" aria-pressed="${focus === p.id}">
       ${p.providerOnly ? `<span class="avatar sm">${ic("handoff")}</span>` : face}<span dir="auto">${nameHtml(p)}</span></button>`;
  }
  const isTeam = r => ["question","reply","handoff"].includes(r.kind);
  const touches = (r,id) => r.from.id === id || r.to?.id === id;
  const statusOf = r => {
    const x = r.exchange;
    if (!x || r.kind !== "question" || x.status === "delivered") return "";
    if (x.status === "blocked") return x.direction === "reply" ? "Reply blocked" : "Blocked";
    return TP_EXCHANGE_STATUS[x.status] || x.status;
  };
  function branchDiagram(events) {
    // Keep each person's track in one column. Draw through a row only
    // between that person's first and last event in this filtered view.
    const tracks = lanes.filter(p => events.some(r => touches(r,p.id)));
    const step = Math.min(15,94/Math.max(1,tracks.length-1));
    const width = Math.ceil(26+(tracks.length-1)*step);
    const span = new Map(tracks.map((p,i) => [p,{x:12+i*step,first:Infinity,last:-1}]));
    events.forEach((r,i) => {
      for (const p of [r.from,r.to].filter(Boolean)) {
        const slot = span.get(p);
        slot.first = Math.min(i,slot.first);
        slot.last = i;
      }
    });
    const radius = Math.min(4.6,step*.39);
    return (r,index) => {
      const a = span.get(r.from).x, b = span.get(r.to || r.from).x;
      const tone = colorOf(r.to || r.from);
      const rails = [];
      for (const [p,{x,first,last}] of span) {
        if (first>index || last<index) continue;
        const y = p===r.from && a!==b ? 10 : 32;
        if (first!==last) rails.push(`<line x1="${x}" x2="${x}" y1="${first===index ? y : 0}"
          y2="${last===index ? y : '100%'}" stroke="${colorOf(p)}"/>`);
      }
      const path = `M${a} 10 C${a} 24 ${b} 18 ${b} 32`;
      const segment = a===b ? "" : `<path d="${path}" class="flow-bridge"/>
        <path d="${path}" class="flow-branch" stroke="${tone}"/>
        <circle cx="${a}" cy="10" r="${radius*.64}" fill="${colorOf(r.from)}"/>`;
      return `<span class="flow-graph" style="width:${width}px" aria-hidden="true">
        <svg width="${width}" height="100%" fill="none"><g class="flow-rails">${rails.join("")}</g>${segment}
          <circle cx="${b}" cy="32" r="${radius+1.6}" class="flow-halo"/>
          <circle cx="${b}" cy="32" r="${radius}" fill="${tone}" class="flow-node"/>
        </svg></span>`;
    };
  }
  function rowHtml(r,index,previous,graph) {
    const day = r.ts ? new Date(r.ts).toDateString() : "";
    const dateBreak = day && day !== previous ? `<div class="flow-day">${esc(date.format(r.ts))}</div>` : "";
    const parties = r.to ? [r.from,r.to] : [r.from];
    const route = parties.map(p => p.name).join(" → ");
    const line = parties.map(p => `<span>${nameHtml(p)}</span>`).join(" → ");
    const kind = r.guidance ? "Guidance" : label[r.kind];
    const status = statusOf(r), problem = status && ["blocked","expired","uncertain"].includes(r.exchange.status);
    const title = [route,kind,status,r.text].filter(Boolean).join(" · ");
    const badge = status || r.guidance || !["direct","answer"].includes(r.kind);
    return `${dateBreak}<button type="button" class="flow-row" data-index="${index}" data-kind="${r.kind}" data-key="${esc(r.key)}"
      ${r.pair ? `data-pair="${esc(r.pair)}"` : ""} aria-current="${selected===r.key}" title="${esc(title)}">
      ${graph(r,index)}
      <span class="flow-copy">
        <span class="flow-line"><strong>${line}</strong><time>${r.ts ? clock.format(r.ts) : ""}</time></span>
        <span class="flow-text" dir="auto">${badge ? `<span class="flow-kind${problem ? " issue" : ""}">${esc(status||kind)}</span>` : ""}${esc(r.text)}</span>
      </span></button>`;
  }
  function draw(reset=false) {
    if (panel.hidden || !data) return;
    const candidate = data.rows.filter(r => mode === "all" || (mode === "team" ? isTeam(r) : touches(r,"you")));
    lanes = data.lanes.filter(p => candidate.some(r => touches(r,p.id)));
    if (!lanes.some(p => p.id === focus)) focus = "";
    const next = focus ? candidate.filter(r => touches(r,focus)) : candidate;
    const more = members.filter(m => {
      const page = pages.get(m.id);
      return page?.first>0 && !!page.messages?.length && page.has_more!==false && (!focus || focus === "you" || focus === `member:${m.id}`);
    });
    const sig = JSON.stringify([mode,focus,lanes.map(p => [p.id,p.name,p.member?.session,p.agent]),
      next.map(r => [r.key,r.ts,r.kind,r.from.id,r.to?.id,r.text,r.guidance,statusOf(r)]),more.map(m => m.id)]);
    visible = next;
    if (sig === signature) return;
    signature = sig;
    const follow = reset || !latest || atEnd();
    const boundary = list.getBoundingClientRect().top;
    const anchor = !follow && $$(".flow-row",list).find(b => b.getBoundingClientRect().bottom>boundary);
    const offset = anchor && anchor.getBoundingClientRect().top-boundary;
    const focused = panel.contains(document.activeElement) ? document.activeElement.dataset : null;
    for (const b of $$("[data-mode]",panel)) b.setAttribute("aria-pressed",String(b.dataset.mode===mode));
    $(".flow-count",panel).textContent = String(next.length);
    heads.hidden = !lanes.length;
    const left = heads.scrollLeft;
    heads.innerHTML = lanes.map(lane).join("");
    heads.scrollLeft = left;
    chip.hidden = !focus;
    chip.innerHTML = focus ? `<button type="button" title="Clear participant filter"><span>${nameHtml(lanes.find(p=>p.id===focus))}</span> ${ic("x")}</button>` : "";
    const graph = branchDiagram(next);
    list.innerHTML = (more.length ? '<button class="flow-earlier" type="button">Load earlier messages</button>' : "")
      + (next.map((r,i) => rowHtml(r,i,next[i-1]?.ts ? new Date(next[i-1].ts).toDateString() : "",graph)).join("")
      || '<p class="flow-empty">No messages in this view yet.</p>');
    const earlier = $(".flow-earlier",list);
    if (earlier) {
      earlier.disabled = loading;
      earlier.onclick = () => timeline ? loadEarlier() : loadTaskHistory(more);
    }
    latest = next.at(-1)?.key || "";
    highlightPair();
    if (follow) list.scrollTop = list.scrollHeight;
    else if (anchor) {
      const replacement = $(`[data-key="${CSS.escape(anchor.dataset.key)}"]`,list);
      if (replacement) list.scrollTop += replacement.getBoundingClientRect().top-boundary-offset;
    }
    if (focused?.key || focused?.lane) {
      const selector = focused.key ? `[data-key="${CSS.escape(focused.key)}"]` : `[data-lane="${CSS.escape(focused.lane)}"]`;
      $(selector,panel)?.focus({preventScroll:true});
    }
    latestButton();
  }
  async function loadTaskHistory(more) {
    if (loading) return;
    loading = true;
    const button = $(".flow-earlier",list);
    button.disabled = true;
    button.textContent = "Loading…";
    const active = () => panel.isConnected && TP.id === task.id;
    let count = 0, failed = 0;
    // Page only on demand. Never merge across a rewrite, a new chat or a task switch.
    const readers = [...more];
    async function read() {
      while (readers.length && active()) {
        const m = readers.shift(), page = TP.pages.get(m.id);
        if (!page?.first) continue;
        try {
          const older = await api(tpReadUrl(m,`limit=80&before=${page.first}`), {cache:"no-store"});
          if (!active()) return;
          const current = TP.pages.get(m.id);
          if (!current || current.first !== page.first || page.taskSession !== current.taskSession
              || page.taskNode !== current.taskNode || current.saved !== page.saved
              || !older.messages?.length || older.first+older.messages.length !== current.first
              || current.transcript !== page.transcript || older.transcript !== current.transcript
              || current.messages_revision !== page.messages_revision || older.messages_revision !== current.messages_revision
              || (!current.saved && older.session?.id !== current.session?.id)
              || (current.saved && older.total !== current.total)) {
            failed++;
            continue;
          }
          TP.pages.set(m.id,{...current,first:older.first,has_more:older.has_more,flowExpanded:true,
            messages:older.messages.concat(current.messages),
            gemini_work:mergeGeminiWork(current.gemini_work,older,older.first)});
          count++;
        } catch { failed++; }
      }
    }
    try {
      await Promise.all([read(),read()]);
      if (!active()) return;
      if (count) renderTimeline(true);
      if (failed) toast("Some earlier messages could not be loaded. Try again.",true);
    } finally {
      loading = false;
      if (active()) {
        const now = $(".flow-earlier",list);
        if (now) { now.disabled=false; now.textContent="Load earlier messages"; }
      }
    }
  }
  function reveal(r) {
    const el = r.anchor && $(`[data-task-message="${CSS.escape(r.anchor)}"]`,chat);
    if (el) {
      if (!wide.matches) collapse();
      if (el.matches("details.tp-exchange")) el.open = true;
      const y = el.getBoundingClientRect().top-chat.getBoundingClientRect().top;
      chat.scrollTop += y - Math.max(14,(chat.clientHeight-el.offsetHeight)/2);
      el.animate([{backgroundColor:"var(--accent-line)"},{backgroundColor:"transparent"}],{duration:1400});
    } else if (r.note) previewFile(r.note.rel);
    else if (r.round) location.hash = "discuss/" + encodeURIComponent(task.id);
    else if (r.exchange) showHandoff(panel,{x:{...r.exchange,task:task.id},label:TP_EXCHANGE_STATUS[r.exchange.status] || "Exchange"});
    else toast("The message is no longer in this chat.");
  }
  function highlightPair() {
    const pair = visible.find(r => r.key === selected)?.pair;
    for (const el of $$("[data-pair]",list)) {
      el.classList.toggle("flow-related",!!pair && el.dataset.pair === pair && el.dataset.key !== selected);
    }
  }
  list.onclick = e => {
    const b = e.target.closest(".flow-row");
    if (!b) return;
    const row = visible[b.dataset.index];
    if (row?.key !== b.dataset.key) return;
    selected = row.key;
    for (const el of $$(".flow-row[aria-current=true]",list)) el.setAttribute("aria-current","false");
    b.setAttribute("aria-current","true");
    highlightPair();
    reveal(row);
  };
  function update(snapshot) {
    const current = getTask();
    if (!panel.isConnected || current?.id !== task.id) return;
    if (timeline) {
      members = snapshot.sources.map(s => s.participant);
      pages = new Map(snapshot.sources.map(s => [s.participant.id,{...s,has_more:s.hasMore}]));
    } else {
      members = TP.members;
      pages = TP.pages;
    }
    data = conversationFlow(current,members,pages,routes,discussion,state.handoffs);
    for (const p of data.lanes) colorOf(p);
    if (!opened && wide.matches && (preference === "open" || (preference === "auto" && data.rows.length))) show(true);
    else draw();
  }
  return {
    receive(payload) {
      const shared = getTask()?.context_sharing !== "off";
      routes = shared ? (payload.collaboration?.flow_exchanges ?? payload.collaboration?.exchanges ?? []) : [];
      discussion = shared ? payload.discussion?.current : null;
    },
    clearShared() {
      routes = [];
      discussion = null;
      $(".tp-relay-dialog",panel)?.close();
      update();
    },
    update,
    dispose() {
      toggle.onclick = null;
      toggle.classList.add("hidden");
      opened = false;
      controls();
      panel.replaceChildren();
      side?.removeEventListener("side-visibility",syncSide);
      document.removeEventListener("keydown",escape);
      document.removeEventListener("pointerdown",outside);
      wide.removeEventListener("change",responsive);
    }
  };
}
