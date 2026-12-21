"use strict";
/* A separate task view. Only the hub can advance turns or route an invitation. */
function pageDiscuss() {
  const route = state.route;
  queueMicrotask(() => {
    const root = $("#roundtable");
    if (root && state.route === route) state.roundtable = mountRoundtable(root, route.split("/")[1]);
  });
  return `<section id="roundtable" aria-labelledby="rt-heading">
    <header class="rt-head">
      <h1 id="rt-heading">${ic("discuss")}Discuss</h1>
      <select id="rt-task" aria-label="Switch discussion task" disabled><option>Loading tasks…</option></select>
      <a class="btn ghost sm hidden" id="rt-back" title="Open task" aria-label="Open task">${ic("tasks")}<span>Open task</span></a>
    </header>
    <div id="rt-warning" role="status"></div>
    <div class="rt-room">
      <section class="rt-stage" aria-label="Roundtable">
        <header><span class="rt-status"></span><span class="rt-count"></span>
          <button type="button" class="icon-btn sm" id="rt-collapse" aria-expanded="true" aria-label="Hide seats" aria-controls="rt-seating">${ic("down")}</button>
        </header>
        <div id="rt-seating"><div class="rt-table"></div></div>
        <footer aria-live="polite"></footer>
      </section>
      <div class="rt-side">
        <div id="rt-startup"></div>
        <div class="rt-body"><div class="rt-empty">Loading roundtable…</div></div>
      </div>
    </div>
  </section>`;
}

function roundtableFace(member) {
  if (!member || member.id === "user") return `<span class="rt-face rt-self">${ic("user")}</span>`;
  const info = agentInfo(member);
  return `<span class="rt-face" data-agent="${esc(member.agent)}">${ic(info.i || "chat")}</span>`;
}

// Put the human at the near edge, the host opposite, and the guests clockwise.
function renderSeats(root, d, options = {}) {
  const table = $(".rt-table", root), active = d.state === "active", setup = d.state === "setup";
  const waiting = d.phase === "waiting";
  const speaker = waiting ? "user" : active ? d.speaker : "";
  const current = speaker && discussionName(d, speaker);
  const host = d.members.find(m => m.id === d.host);
  const guests = d.members.filter(m => m !== host);
  const user = {id:"user", handle:"You"}, split = Math.floor(guests.length / 2);
  const seats = [user, ...guests.slice(0,split), host, ...guests.slice(split)].filter(Boolean);
  const key = JSON.stringify([seats.map(m=>[m.id,m.handle,m.agent,m.optional]),d.host,speaker,d.state,
    d.round,d.rounds,d.phase,d.submitted,d.next_speaker,d.finishing,d.detail,d.messages?.length,options.pending]);
  if (table._key === key) return;
  table._key = key;
  const label = d.finishing ? "Wrapping up" : waiting ? "Your turn" : ({setup:"Preview", active:"Live", paused:"Paused",
    finished:"Finished", stopped:"Ended", blocked:"Blocked", starting:"Starting"})[d.state] || "Roundtable";
  const status = $(".rt-status", root);
  status.textContent = label;
  status.dataset.status = waiting ? "waiting" : d.state;
  $(".rt-count", root).textContent = `${seats.filter(m => !m.optional).length} at the table`;
  const next = active && d.next_speaker && d.next_speaker !== speaker && discussionName(d, d.next_speaker);
  const footer = $(".rt-stage footer", root);
  const present = d.detail ? "Waiting for" : !d.submitted ? "Next turn" :
    d.phase === "summary" ? "Summarizing" : d.phase === "opening" ? "Opening" : "Speaking";
  const hint = setup ? "Select a seat to add or remove an agent" : waiting ? "Add a point to continue" :
    active ? "" : d.state === "finished" ? "Review the host’s summary" : d.state === "paused" ?
    "Resume when you’re ready" : d.state === "blocked" ? "Check the task for details" : "Discussion ended";
  if (setup && !guests.length) footer.textContent = "You and the host can discuss one-on-one";
  else if (hint) footer.textContent = hint;
  else footer.innerHTML = `<span>${esc(present)} <b>${esc(current)}</b></span>${next
    ? `${ic("right")}<span>Next <b>${esc(next)}</b></span>` : ""}`;

  table.dataset.size = seats.length;
  const focus = table.contains(document.activeElement) && document.activeElement.dataset.member;
  const wave = speaker && d.submitted && !d.detail && !waiting;
  const center = setup ? "Roundtable" : `Round ${d.round}` +
    (d.rounds ? ` <small>/ ${d.rounds}</small>` : "");
  const mark = setup ? "discuss" : waiting ? "user" : d.state === "paused" ? "pause" :
    d.state === "finished" ? "check" : d.state === "blocked" ? "alert" : d.state === "stopped" ? "stop" : "chat";
  table.innerHTML = `<div class="rt-surface" aria-hidden="true">
      <div class="rt-core">${wave ? '<span class="rt-wave"><i></i><i></i><i></i><i></i><i></i></span>' : ic(mark)}
        <strong>${center}</strong><span class="rt-track">${Array.from({length:d.rounds <= 3 ? d.rounds : 0},(_, i)=>
          `<i class="${!setup && i < d.round ? "filled" : ""}"></i>`).join("")}</span>
      </div>
    </div>` + seats.map((m,i) => {
    const human = m === user, leads = m === host, speaking = speaker === m.id;
    const angle = 2 * Math.PI * i / seats.length;
    const latest = d.messages?.some(msg => msg.author === m.id);
    const speak = human && discussionLive(d) && !d.finishing;
    const action = setup ? human ? "Enter a topic" : leads ? "Change host" : m.optional ? "Add to discussion" : "Remove from discussion"
      : speak ? "Add a point" : latest ? "Show latest message" : "";
    const cls = [leads && "is-host",speaking && "is-current",m.optional && "is-optional"].filter(Boolean).join(" ");
    const title = [m.handle,leads ? "Host" : m.role,action].filter(Boolean).join(" · ");
    const tag = leads ? `<span class="rt-pin">${ic("crown")}</span>` :
      m.optional ? `<span class="rt-pin">${ic("plus")}</span>` : "";
    return `<button type="button" data-member="${esc(m.id)}" class="rt-seat ${cls}" title="${esc(title)}"
        aria-label="${esc(title)}" ${speaking ? 'aria-current="true"' : ""}
        ${!action || options.pending ? "disabled" : ""}
        style="--x:${(50-50*Math.sin(angle)).toFixed(3)}%;--y:${(50+50*Math.cos(angle)).toFixed(3)}%">
      ${roundtableFace(m)}${tag}<span class="rt-person">${esc(m.handle)}</span>
    </button>`;
  }).join("");
  for (const seat of $$(".rt-seat", table)) {
    if (seat.dataset.member === focus) seat.focus({preventScroll:true});
    seat.onclick = () => {
      const id = seat.dataset.member;
      if (setup) return options.select(id);
      if (id === "user" && discussionLive(d) && !d.finishing) return $("#tp-discuss-input", root)?.focus();
      const msg = $$("#tp-discuss-log article", root).findLast(el=>el.dataset.author === id);
      if (msg) {
        msg.scrollIntoView({block:"center"});
        if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
          msg.animate([{backgroundColor:"var(--accent-soft)"},{backgroundColor:"transparent"}],{duration:1100});
      }
    };
  }
}
function mountRoundtable(root, requested) {

  const picker = $("#rt-task", root), body = $(".rt-body", root), warning = $("#rt-warning", root);
  const controller = new AbortController();
  const get = path => api(path, {cache:"no-store",signal:controller.signal});
  const current = () => root.isConnected && !controller.signal.aborted;
  let tid, base, launch, timer, busy = false, reading = false, revision = 0, mode = "", previous = "";
  let view, stream, roster = [], summaries = [], lastIndex = 0;
  const task = () => state.tasks.find(t => t.id === tid);
  picker.onchange = () => { location.hash = "discuss/" + encodeURIComponent(picker.value); };
  const toggle = $("#rt-collapse", root);
  toggle.onclick = () => {
    const hidden = root.classList.toggle("rt-collapsed");
    toggle.setAttribute("aria-expanded", String(!hidden));
    toggle.setAttribute("aria-label",hidden ? "Show seats" : "Hide seats");
  };

  function navigation() {
    const options = quickTasks().map(t => {
      const meta = t.id === tid && view ? view.current : summaries.find(s => s.task === t.id);
      const status = discussionLive(meta) ? meta.finishing ? "Wrapping up" : meta.state === "paused" ? "Paused" : "Live" : "";
      return `<option value="${esc(t.id)}">${esc([t.id,t.title,status].filter(Boolean).join(" · "))}</option>`;
    }).join("");
    if (picker._options !== options) {
      picker.innerHTML = picker._options = options;
      picker.value = tid;
      picker.disabled = !options;
    }
    const back = $("#rt-back",root);
    back.classList.toggle("hidden",!task());
    if (task()) back.href = taskPageHash(tid);
  }
  function empty(message, link) {
    mode = "empty";
    body.innerHTML = `<div class="rt-empty">${ic("discuss")}<p>${esc(message)}</p>${link || ""}</div>`;
    $(".rt-table",root).replaceChildren();
    $(".rt-table",root)._key = null;
    root.classList.add("rt-unavailable");
  }
  function setup(members) {
    mode = "setup";
    previous = view.current?.id || "";
    root.classList.remove("rt-unavailable");
    body.innerHTML = '<section id="rt-setup" class="td-dialog"></section>';
    const target = $("#rt-setup", body);
    discussionSetup(target,members,submit,{
      previous, draft:discussionSetups.get(tid),
      cancel: () => previous ? showDiscussion(view.current) : location.assign(taskPageHash(tid)),
      onChange:draft => {
        discussionSetups.set(tid, draft);
        const chosen = members.filter(m => draft.members.includes(m.id));
        if (draft.invite) chosen.push({agent:draft.invite,id:"invite",handle:AGENTS[draft.invite].label});
        const available = members.filter(m => !draft.members.includes(m.id)).map(m => ({...m,optional:true}));
        // The roster remains complete when there are more people than seats.
        const preview = [chosen.find(m => m.id === draft.host),
          ...chosen.filter(m => m.id !== draft.host), ...available].slice(0,6);
        const select = id => {
          if (busy) return;
          const form = $("form",target).elements;
          if (id === "user") return form.topic.focus();
          if (id === draft.host) return form.host.focus();
          if (id === "invite") {
            form.invite.value = "";
            form.invite.dispatchEvent(new Event("change",{bubbles:true}));
          } else $$('[name="member"]',target).find(el=>el.value === id)?.click();
        };
        renderSeats(root,{state:"setup",members:preview,host:draft.host,rounds:0},{select});
      }
    });
  }
  async function loadSetup() {
    const visible = ++revision;
    const updatePrompts = launch.receive();
    const chats = await get(base + "/chats");
    if (!current() || visible !== revision) return;
    updatePrompts(chats);
    roster = chats.participants || [];
    if (chats.discussion) view = chats.discussion;
    if (view.current && (discussionLive(view.current) || view.current.id !== previous)) return showDiscussion(view.current);
    const eligible = roster.filter(discussionMember);
    if (!view.enabled || !eligible.length) {
      const text = task()?.status === "done" ? "This task is complete." : !view.enabled ?
        "Enable task sharing to start a discussion." : "Add a local, non-isolated agent to this task to begin.";
      empty(text,`<a class="btn ghost sm" href="${taskPageHash(tid)}">Open task</a>`);
      return;
    }
    setup(eligible);
  }

  function showDiscussion(d) {
    root.classList.remove("rt-unavailable");
    if (mode !== d.id) {
      mode = d.id;
      body.innerHTML = `<section id="rt-live">
        <header><div class="rt-tools">
          <h2>Transcript</h2><div class="td-controls"></div>
          <button type="button" class="btn soft sm hidden" id="rt-new">${ic("plus")}New discussion</button>
        </div>
        <h3 dir="auto">${esc(d.topic)}</h3></header>
        <div class="td-stream"></div></section>`;
      $("#rt-new",body).onclick = async e => {
        const button = e.currentTarget;
        previous = d.id;
        button.disabled = true;
        try { await loadSetup(); }
        catch (err) { if (current()) warning.textContent = err.message; }
        finally { button.disabled = false; }
      };
      $(".td-controls",body).onclick = e => {
        const b = e.target.closest("[data-discuss]");
        if (b && !b.disabled) submit({action:b.dataset.discuss,id:d.id});
      };
      stream = bindDiscussionFeed($(".td-stream",body),d,submit,roundtableFace);
    }
    $("#rt-new",body).classList.toggle("hidden",discussionLive(d) || !view.enabled);
    navigation();
    renderSeats(root,d,{pending:busy});
    discussionControls(body,d,busy);
    stream(d,busy);
    const log = $("#tp-discuss-log",body);
    if (d.state === "finished" && log.lastElementChild?.dataset.author === d.host)
      log.lastElementChild.classList.add("rt-summary");
  }

  function paint() {
    const d = view.current;
    if (d && !(mode === "setup" && previous === d.id && !discussionLive(d))) return showDiscussion(d);
    if (mode !== "setup" || !view.enabled) return loadSetup();
  }

  async function submit(action) {
    if (!current() || busy || discussionPending.has(tid)) return;
    busy = true;
    ++revision;
    const starting = action.action === "start";
    const error = $(".td-error",body);
    if (error) error.textContent = "";
    if (!starting) showDiscussion(view.current);
    discussionPending.add(tid);
    let check;
    async function startup() {
      const receive = launch.receive();
      try {
        const data = await get(base+"/launch-prompts");
        if (current() && busy && mode === "setup") receive(data);
      } catch { /* The launch result also reports terminal failures. */ }
      if (current() && busy && mode === "setup") check = setTimeout(startup,1000);
    }
    try {
      if (starting) {
        const latest = await get(base+"/chats");
        if (!current()) return;
        if (action.members.some(id => !latest.participants.some(now=>now.id === id && discussionMember(now)
            && now.session === roster.find(m=>m.id === id)?.session))) {
          await loadSetup();
          throw new Error("The task roster changed. Review your selection before starting.");
        }
        check = setTimeout(startup,500);
      }
      const result = await post(base+"/discussion",action);
      if (starting) discussionSetups.delete(tid);
      if (action.action === "message") discussionDrafts.delete(action.id);
      if (!current()) return;
      view = result;
      if (action.action === "message") $("#tp-discuss-input",body).value = "";
      lastIndex = 0;
    } catch (err) {
      if (current()) ($(".td-error",body) || warning).textContent = err.message;
    } finally {
      clearTimeout(check);
      busy = false;
      discussionPending.delete(tid);
      if (current()) {
        if (starting) launch.receive()({launch_prompts:[]});
        if (view.current && (!starting || discussionLive(view.current))) showDiscussion(view.current);
        if (action.action === "message") $("#tp-discuss-input",body)?.focus({preventScroll:true});
        schedule(250);
      }
    }
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (current()) timer = setTimeout(refresh,delay);
  }
  async function refresh() {
    if (!current() || busy || reading || document.hidden) return schedule(1500);
    reading = true;
    const request = revision;
    try {
      if (Date.now()-lastIndex > 12000) {
        summaries = (await get("/api/discussions")).items;
        lastIndex = Date.now();
      }
      if (!current() || request !== revision) return;
      if (!tid) {
        tid = requested || summaries.find(d=>discussionLive(d))?.task || recentTaskIds.find(id =>
          state.tasks.some(t=>t.id === id && t.status !== "done")) || summaries[0]?.task ||
          projTasks().find(t=>t.status !== "done")?.id || quickTasks()[0]?.id;
        if (tid) {
          base = `/api/tasks/${encodeURIComponent(tid)}`;
          launch = mountLaunchPrompts(tid,$("#rt-startup",root));
          if (!requested) {
            state.route = "discuss/" + tid;
            history.replaceState(history.state,"","#discuss/"+encodeURIComponent(tid));
          }
        }
      }
      navigation();
      if (!task()) return empty(tid ? "Task no longer available." : "Create a task to begin.",
        '<a class="btn ghost sm" href="#tasks">View tasks</a>');
      const d = view?.current;
      const since = d?.updated ? "?since=" + encodeURIComponent([d.id,d.updated,Number(view.enabled)].join(".")) : "";
      const next = await get(base + "/discussion" + since);
      if (!current() || request !== revision) return;
      warning.textContent = "";
      if (next.unchanged) return;
      view = next;
      await paint();
    } catch (err) {
      if (current() && !busy) {
        if (err.status === 404) empty("Discussions are unavailable for this task.",'<a href="#tasks">View tasks</a>');
        else warning.textContent = "Could not refresh the discussion. Retrying…";
      }
    } finally {
      reading = false;
      schedule(discussionLive(view?.current) ? 1300 : 4000);
    }
  }
  refresh();
  return {refresh,dispose() { clearTimeout(timer); controller.abort(); launch?.dispose(); }};
}
