"use strict";

// This route never uses the regular chat, steering, file upload or keyboard APIs.
function sideCommand(text, task = false) {
  const address = task && tpAddress(text);
  const prefix = address ? tpRecipientPrefix(text)[0] : "";
  const command = /^\s*\/(?:btw|side)(?=\s|$)([\s\S]*)$/i.exec(text.slice(prefix.length));
  return command ? {address, prefix, question:command[1].trim()} : null;
}

// Poll only a short-lived receipt. A redrawing CLI may hide its composer
// while Gemini is still writing the user entry to the main transcript.
async function sideRecorded(dest, receipt, valid) {
  const url = new URL(dest.url, location.href);
  url.searchParams.set("receipt",receipt);
  const deadline = Date.now() + 60000;
  for (let delay = 600; valid() && Date.now() < deadline; delay = Math.min(4000,delay * 2)) {
    await new Promise(resolve => setTimeout(resolve,delay));
    if (!valid() || Date.now() >= deadline) break;
    if (document.hidden) continue;
    try {
      const result = await api(url.pathname + url.search,{cache:"no-store",signal:AbortSignal.timeout(5000)});
      if (result.delivery === "recorded") return valid();
      if (result.delivery !== "pending") break;
    } catch (error) {
      if (error.status && error.status < 500) break;
    }
  }
  return false;
}

function mountSideQuestion(prefix) {
  const task = prefix === "tp", toggle = $("#"+prefix+"-btw-toggle"), panel = $("#"+prefix+"-btw");
  const chat = $(task ? "#tp-chat" : "#chat");
  const supported = m => followupCli(m) && m.node === "mac" && !m.isolation_id && !m.sleeping
    && !["offline","unavailable","changed"].includes(m.state);
  let live = null;

  function target() {
    const member = task ? currentTarget() : sessionTaskMember();
    const source = task ? member : state.cur;
    if (!supported(source) || (!task && (sessionIsolation() || (state.sessionTaskMemberId && !member)))) return null;
    const url = task ? tpUrl(source).replace("?","/side-question?") : taskChatUrl(source,"/side-question");
    return {url, agent:source.agent, label:member ? memberDisplay(member) : runningName(source), hash:location.hash};
  }
  function visible(value) {
    const restore = chat.clientHeight ? preserveChat(chat) : null;
    panel.hidden = !value;
    toggle.setAttribute("aria-expanded",String(value));
    panel.dispatchEvent(new Event("side-visibility"));
    restore?.();
  }
  function close(focus = false) {
    if (!live) return;
    const previous = live;
    live = null;
    if (focus && previous.active()) toast("Sidebar hidden. Reopen BTW to exit the native side chat.");
    previous.dispose();
    visible(false);
    panel.replaceChildren();
    if (focus) toggle.focus({preventScroll:true});
  }
  function refresh() {
    toggle.classList.toggle("hidden",task ? !TP.members.some(supported) : !target());
    if (live && !live.current()) close();
    else if (live) live.rename(target().label);
  }
  function open() {
    const dest = target();
    if (live && !live.current()) close();
    if (!dest) {
      toast("Choose one live local agent for a side question.",true);
      return null;
    }
    if (!live) {
      dest.matches = () => {
        if (!panel.isConnected || dest.hash !== location.hash) return false;
        const now = target();
        return now?.url === dest.url && now.agent === dest.agent;
      };
      const current = () => live?.current === current && dest.matches();
      live = sideQuestionView(panel,dest,current,() => close(true));
      visible(true);
    }
    live.focus();
    return live;
  }
  toggle.onclick = () => live ? close(true) : open()?.read();
  refresh();
  return {
    refresh,
    async shortcut(question) {
      const view = open();
      return view ? view.shortcut(question) : false;
    },
    dispose() {
      close();
      toggle.onclick = null;
      toggle.classList.add("hidden");
    }
  };
}

function sideQuestionView(panel, dest, current, close) {
  const controller = new AbortController(), {signal} = controller;
  const agent = agentInfo(dest), command = dest.agent === "codex" ? "/side" : "/btw";
  panel.innerHTML = `<header class="btw-head">
      <span class="avatar sm" style="--c:${esc(agent.c)}">${agent.i ? ic(agent.i) : esc(agent.letter)}</span>
      <div><strong>Side question</strong><div class="muted small" data-btw-name></div></div>
      <code>${command}</code>
      <button type="button" class="icon-btn sm" title="Hide sidebar only" aria-label="Hide side question" data-btw-close>${ic("x")}</button>
    </header>
    <div class="btw-thread">
      <div class="btw-intro">${ic("chat")}<strong>Ask <bdi data-btw-name></bdi> on the side</strong>
        <span>Use this conversation’s native ${command} command while keeping your main draft.</span></div>
      <div data-btw-question hidden></div>
      <div data-btw-answer hidden></div>
      <button type="button" class="btn ghost sm" data-btw-forward hidden>${ic("send2")} Send to main</button>
      <div data-btw-status role="status"></div>
    </div>
    <div class="btw-keys" hidden></div>
    <form class="btw-form">
      <textarea data-btw-input rows="2" aria-label="Side question" placeholder="Ask a side question…"></textarea>
      <div><small class="muted">Checking chat…</small>
        <button data-btw-send type="submit" aria-keyshortcuts="Meta+Enter Control+Enter" class="btn primary sm" disabled>${ic("send")} Ask</button>
      </div>
    </form>
    <section class="btw-transfer" hidden aria-label="Send to main">
      <strong>Send to <bdi data-btw-name></bdi> in the main chat</strong>
      <small class="muted">This exits the side chat. If the agent is busy, your message will guide its current turn.</small>
      <textarea data-btw-review aria-label="Message for main chat"></textarea>
      <small class="muted" data-btw-review-status role="status"></small>
      <div>
        <small class="muted" data-btw-count></small>
        <button type="button" data-btw-cancel class="btn ghost sm">Cancel</button>
        <button type="button" data-btw-confirm aria-keyshortcuts="Meta+Enter Control+Enter" class="btn primary sm">${ic("send2")} Send</button>
      </div>
    </section>`;
  const names = $$("[data-btw-name]",panel);
  function rename(label) {
    dest.label = label;
    for (const el of names) if (el.textContent !== label) el.textContent = el.title = label;
  }
  rename(dest.label);
  const field = $("[data-btw-input]",panel), send = $("[data-btw-send]",panel);
  const hint = $(".btw-form small",panel);
  const question = $("[data-btw-question]",panel), answer = $("[data-btw-answer]",panel);
  const keys = $(".btw-keys",panel), status = $("[data-btw-status]",panel);
  const forward = $("[data-btw-forward]",panel), preview = $(".btw-transfer",panel);
  const review = $("[data-btw-review]",panel), reviewStatus = $("[data-btw-review-status]",panel);
  const confirm = $("[data-btw-confirm]",panel), cancel = $("[data-btw-cancel]",panel);
  const labels = new Map([["Tab","Expand / collapse"],["Up","↑"],["Down","↓"],["Left","←"],["Right","→"],
    ["S-Left","Previous"],["S-Right","Next"],
    ["Escape","Exit (Esc)"],["C-c","Stop & leave (Ctrl+C)"]]);
  let frame, binding, timer, reading, posting = false, stopped = false;
  let autoExpand = true;
  let notice = "", failure = "", readError = "", ignoredAnswer = "", lastAnswer = "", waiting = false;
  let draft = null;
  const focus = () => (draft ? review : field).focus({preventScroll:true});
  // A native slash command is one line. Keep the editor and main transfers multiline.
  const singleLine = text => text.replace(/\r\n?|\n|\u2028|\u2029/g," ");
  const invalid = text => /[\x00-\x1f\x7f-\x9f]/.test(singleLine(text)) || [...text].length > 500;
  const issue = text => invalid(text) ? "Use up to 500 characters without control characters." : "";
  function controls() {
    const warning = issue(field.value);
    send.disabled = !!draft || posting || !frame?.ready || !field.value.trim() || !!warning;
    field.readOnly = posting;
    hint.textContent = frame?.ready ? sendHint + (singleLine(field.value) !== field.value ? " · Line breaks send as spaces" : "")
      : frame?.active ? "Side question open"
      : readError || frame ? "Chat unavailable" : "Checking chat…";
    const message = warning || failure || readError || (posting ? "Sending…" : notice || frame?.reason || "");
    if (status.textContent !== message) status.textContent = message;
    status.classList.toggle("btw-error",!!(warning || failure || readError));
    for (const b of $$("button",keys)) b.disabled = posting;
    forward.hidden = posting || !frame?.active || answer.hidden || !frame.transfer;
    if (!draft) return;
    // Keep the editable copy stable even if an agent redraws or closes its card.
    if (frame && (!frame.active || frame.transfer !== draft.transfer || answer.hidden))
      draft.error ||= "The side answer changed. Copy your edits or cancel to review the latest answer.";
    const length = [...review.value.trim()].length;
    const error = draft.error || readError || (length > 4000 ? "Shorten the message to 4,000 characters." : "");
    review.readOnly = cancel.disabled = posting;
    confirm.disabled = posting || !length || !!error || !frame;
    reviewStatus.textContent = error || (posting ? "Sending…" : sendHint);
    reviewStatus.classList.toggle("btw-error",!!error);
    $("[data-btw-count]",panel).textContent = length + " / 4000";
  }
  function paint() {
    const text = frame?.active && typeof frame.answer === "string" ? frame.answer.trim() : "";
    const prompt = frame?.active && typeof frame.question === "string"
      ? frame.question.trim().replace(/^\/(?:btw|side)\s+/i,"") : "";
    // A CLI can keep showing the previous turn while rendering the new question.
    const stale = waiting && prompt && prompt !== question.textContent;
    const fresh = !stale && text && (prompt || text !== ignoredAnswer) ? text : "";
    if (prompt && !stale) {
      question.textContent = prompt;
      question.hidden = false;
    } else if (!waiting && frame?.active && !prompt) {
      question.hidden = true;
    }
    if (fresh) {
      lastAnswer = fresh;
      waiting = false;
      notice = "";
    }
    answer.hidden = !fresh;
    if (answer.textContent !== fresh) answer.textContent = fresh;
    $(".btw-intro",panel).hidden = !question.hidden || !!frame?.active;
    if (frame?.active && !fresh && !waiting) notice = "Waiting for a readable answer. You can check Terminal.";
    if (!frame?.active && !waiting) {
      notice = "";
      question.hidden = true;
      $(".btw-intro",panel).hidden = false;
    }
    const options = Array.isArray(frame?.controls) ? frame.controls.filter(key => labels.has(key)) : [];
    if (frame?.tab_action === "expand") labels.set("Tab","Expand");
    if (frame?.tab_action === "collapse") labels.set("Tab","Collapse");
    const list = options.map(key => labels.get(key)).join(" ");
    if (keys.dataset.list !== list) {
      keys.dataset.list = list;
      keys.hidden = !options.length;
      keys.innerHTML = options.map(key => `<button type="button" class="btn ghost xs" data-btw-key="${key}">${labels.get(key)}</button>`).join("");
    }
    controls();
    // Consume the first verified toggle on open or after asking. Polling must
    // never undo a manual collapse or toggle a card which is already expanded.
    if (autoExpand && dest.agent === "agy" && frame?.active && !draft && !stale && prompt
        && frame.tab_action && options.includes("Tab")) {
      autoExpand = false;
      return frame.tab_action === "expand";
    }
    return false;
  }
  async function read() {
    if (reading) return reading;
    if (!current() || document.hidden || stopped || posting) return;
    clearTimeout(timer);
    let expand = false;
    reading = api(dest.url,{cache:"no-store",signal}).then(next => {
      if (!current()) return;
      if (!next.binding || next.agent !== dest.agent || (binding && binding !== next.binding)) {
        stopped = true;
        throw new Error("The conversation changed. Reopen Side question.");
      }
      binding = next.binding;
      readError = "";
      frame = next;
      expand = paint();
    }).catch(error => {
      if (!current()) return;
      frame = null;
      readError = error.message;
      paint();
    }).finally(() => {
      reading = null;
      if (!current() || stopped || document.hidden) return;
      if (expand) submit("","Tab");
      else timer = setTimeout(read,1500);
    });
    return reading;
  }
  async function submit(text, key = "") {
    if (draft || posting || !current() || document.hidden) return false;
    if (key ? !labels.has(key) || !frame?.controls?.includes(key) : !frame?.ready || !text.trim() || invalid(text)) return false;
    // Serialize with polling. Use only the screen the user actually clicked on.
    const screen = frame.screen, branch = frame.branch;
    if (reading) await reading;
    if (draft || posting || !current() || !frame || document.hidden) return false;
    if (key && (screen !== frame.screen || !frame.controls?.includes(key))) {
      failure = "The side conversation changed. Review it before trying again.";
      controls();
      return false;
    }
    if (!key && (!frame.ready || field.value !== text || branch !== frame.branch)) return false;
    clearTimeout(timer);
    posting = true;
    failure = "";
    controls();
    const payload = key ? {binding,key,screen} : {binding,question:singleLine(text).trim()};
    if (!key && branch) payload.branch = branch;
    try {
      const result = await api(dest.url,{method:"POST",signal,headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      if (!current()) return false;
      if (!result?.ok || (!key && !result.submitted)) throw new Error(result?.error || "Submission unconfirmed. Check Terminal.");
      if (key) {
        waiting = false;
        ignoredAnswer = "";
        autoExpand = false;
      }
      if (!key) {
        ignoredAnswer = frame.active ? lastAnswer : "";
        question.textContent = payload.question;
        question.hidden = false;
        answer.hidden = true;
        answer.textContent = "";
        $(".btw-intro",panel).hidden = true;
        field.value = "";
        waiting = true;
        autoExpand = true;
        notice = "Waiting for an answer…";
      }
      return true;
    } catch (error) {
      if (current()) failure = error.message;
      return false;
    } finally {
      if (current()) {
        posting = false;
        frame = null;
        keys.hidden = true;
        delete keys.dataset.list;
        controls();
        read();
      }
    }
  }
  forward.onclick = () => {
    if (draft || posting || !current() || forward.hidden) return;
    draft = {transfer:frame.transfer, error:""};
    review.value = question.hidden ? answer.textContent : "问　" + question.textContent + "\n\n答　" + answer.textContent;
    preview.hidden = false;
    controls();
    focus();
    review.setSelectionRange(0,0);
  };
  review.oninput = controls;
  cancel.onclick = () => {
    if (posting) return;
    draft = null;
    review.value = "";
    preview.hidden = true;
    controls();
    if (forward.hidden) focus();
    else forward.focus({preventScroll:true});
  };
  confirm.onclick = async () => {
    if (posting || !draft || !current() || document.hidden || confirm.disabled) return;
    posting = true;
    controls();
    try {
      if (reading) await reading;
      if (!current() || document.hidden || draft.error || !frame?.active || draft.transfer !== frame.transfer) return;
      clearTimeout(timer);
      const payload = {binding, transfer:draft.transfer, text:review.value.trim()};
      let result = await api(dest.url,{method:"POST",signal,headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      if (!current()) return;
      if (dest.agent === "agy" && !result?.ok && result?.delivery === "unknown" && result.receipt) {
        reviewStatus.textContent = "Checking Gemini’s main chat. No message will be resent.";
        if (await sideRecorded(dest,result.receipt,current))
          result = {ok:true,main:true,followup:"steer",delivery:"recorded"};
        if (!current()) return;
      }
      if (!result?.ok || !result.main) throw new Error(result?.error || "Delivery unconfirmed. Check the main chat.");
      const steer = result.followup === "steer";
      let feedbackText = steer ? "Sent as guidance" : "Sent to main chat";
      let pending = false;
      if (dest.agent === "agy") {
        if (steer && ["accepted","queued","recorded"].includes(result.delivery)) {
          pending = result.delivery !== "recorded";
          feedbackText = followupReceipt("steer",result,dest.agent);
        } else if (!result.followup && result.delivery === "delivered") {
          feedbackText = "Recorded in Gemini’s main chat.";
        } else {
          throw new Error("Delivery unconfirmed. Check the main chat before retrying.");
        }
      }
      frame = null;
      waiting = false;
      close();
      const feedback = toast(dest.label + " · " + feedbackText,false,pending);
      if (pending && result.receipt) {
        sideRecorded(dest,result.receipt,dest.matches).then(recorded => {
          if (!recorded) return;
          feedback.remove();
          toast(dest.label + " · Recorded in Gemini’s main chat.");
        });
      }
    } catch (error) {
      if (current()) draft.error = error.message || "Check the main chat before retrying.";
    } finally {
      if (current()) {
        posting = false;
        controls();
        read();
      }
    }
  };
  keys.onclick = e => {
    const button = e.target.closest("[data-btw-key]");
    if (button) submit("",button.dataset.btwKey);
  };
  $("[data-btw-close]",panel).onclick = close;
  $("form",panel).onsubmit = e => { e.preventDefault(); submit(field.value); };
  field.oninput = () => { failure = ""; controls(); };
  panel.addEventListener("keydown",e => {
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && e.target === (draft ? review : field)) {
      e.preventDefault(); e.stopPropagation();
      if (!e.repeat) (draft ? confirm : send).click();
    } else if (e.key === "Escape") {
      e.preventDefault(); e.stopPropagation();
      if (draft) cancel.click();
      else close();
    }
  },{signal});
  for (const type of ["dragover","drop"]) panel.addEventListener(type,e => {
    e.stopPropagation(); e.preventDefault();
  },{signal});
  document.addEventListener("visibilitychange",() => {
    clearTimeout(timer);
    if (!document.hidden) read();
  },{signal});
  return {
    current, focus, read, rename, active: () => !!frame?.active || waiting,
    async shortcut(text) {
      if (draft || posting) return false;
      if (text && field.value && field.value !== text) {
        toast("Finish your draft in Side question first.",true);
        return false;
      }
      if (text) field.value = text;
      controls();
      await read();
      if (!current()) return false;
      if (!text) return true;
      if (field.value !== text) return false;
      return submit(text);
    },
    dispose() { clearTimeout(timer); controller.abort(); }
  };
}
