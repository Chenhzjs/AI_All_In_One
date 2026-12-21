"use strict";

// tmux screen snapshots stay selectable. Only this focused input owns keystrokes.
function terminalKeyboard() {
  const screen = $("#screen"), input = $("#terminal-input"), indicator = $("#terminal-focus");
  const names = {Enter:"Enter", Escape:"Escape", Tab:"Tab", Backspace:"BSpace", Delete:"Delete",
    ArrowUp:"Up", ArrowDown:"Down", ArrowLeft:"Left", ArrowRight:"Right", Home:"Home", End:"End",
    PageUp:"PageUp", PageDown:"PageDown"};
  let channel, composing = false, refreshTimer;
  function address() {
    if (!hasTerminal(state.cur) || state.tab !== "screen" || taskChatChanged() ||
        state.taskChatError || !screen.getClientRects().length) return "";
    return taskChatUrl(state.cur, "/keys");
  }
  function current(c) {
    return channel === c && c.hash === location.hash && c.url === address() &&
      (!c.transcript || c.transcript === (state.read?.transcript || state.cur.transcript));
  }
  function reset() {
    if (channel) clearTimeout(channel.timer);
    channel = null;
    clearTimeout(refreshTimer);
    composing = false;
    input.value = "";
    input.blur();
  }
  function stop(message) {
    reset();
    toast(message, true);
  }

  // A failed write makes subsequent Enter unsafe. Discard the remaining queue,
  // and never retry a keystroke or transfer it to a different pane.
  async function drain(c) {
    if (c.running) return;
    c.running = true;
    try {
      while (c.queue.length) {
        if (channel !== c) return;
        if (!current(c)) return stop("The terminal changed. Check it before typing again.");
        const body = c.queue.shift();
        const result = await post(c.url, body);
        if (result?.ok === false) throw new Error(result.error || "Terminal input was declined.");
      }
      if (current(c)) {
        clearTimeout(refreshTimer);
        refreshTimer = setTimeout(() => { if (current(c)) poll(); }, 65);
      }
    } catch (error) {
      if (channel === c) stop(error.message || "Input interrupted. Check the terminal before continuing.");
    } finally { c.running = false; }
  }
  function send(body) {
    if (!channel || !current(channel)) return stop("Click the current terminal to type.");
    const c = channel;
    if (body.text != null) {
      if (!body.text) return;
      if (sessionIsolation()) return stop("Use the message box for text in an isolated session.");
      if (body.text.length > 4096 || /[\p{Cc}\p{Cs}\u2028\u2029]/u.test(body.text))
        return stop("Type one line at a time. Use the message box for longer or multiline text.");
    }
    const last = c.queue.at(-1);
    if (body.text && last?.text && last.text.length + body.text.length <= 4096) last.text += body.text;
    else c.queue.push(body);
    clearTimeout(c.timer);
    if (body.keys) drain(c);
    else c.timer = setTimeout(() => drain(c), 30);
  }
  function focus() {
    const url = address();
    if (!url || $("dialog[open]")) return;
    if (!channel || !current(channel)) {
      reset();
      channel = {hash:location.hash, url, transcript:state.read?.transcript || state.cur.transcript, queue:[]};
    }
    input.focus({preventScroll:true});
  }
  function key(k) { send({keys:[k]}); }
  function flush() {
    if (composing || !input.value) return;
    const text = input.value;
    input.value = "";
    if (document.activeElement === input) send({text});
  }
  input.onfocus = () => {
    indicator.textContent = "Typing in terminal";
    if (!channel) focus();
  };
  input.onblur = () => {
    indicator.textContent = "Click terminal to type";
    composing = false;
    input.value = "";
  };
  input.oncompositionstart = () => { composing = true; };
  input.oncompositionend = () => { composing = false; queueMicrotask(flush); };
  input.oninput = e => { if (!e.isComposing) flush(); };
  input.onpaste = e => {
    e.preventDefault();
    send({text:e.clipboardData?.getData("text/plain") || ""});
  };
  input.ondrop = e => e.preventDefault();
  input.onbeforeinput = e => {
    if (composing || e.isComposing) return;
    const k = {deleteContentBackward:"BSpace", deleteContentForward:"Delete", insertLineBreak:"Enter",
      insertParagraph:"Enter"}[e.inputType];
    if (k) { e.preventDefault(); key(k); }
  };
  input.onkeydown = e => {
    e.stopPropagation();
    if (composing || e.isComposing || e.keyCode === 229) return;
    if (e.ctrlKey && e.shiftKey && e.key === "F2") {
      e.preventDefault();
      input.blur();
      $("#input").focus();
      if (document.activeElement !== $("#input")) $('#tabs [data-tab="chat"]').focus();
      return;
    }
    if (e.metaKey || e.altKey) return;
    let k = names[e.key];
    if (e.ctrlKey) {
      if (e.shiftKey || !/^[acdeklortuw]$/i.test(e.key)) return;
      k = "C-" + e.key.toLowerCase();
    } else if (k === "Tab" && e.shiftKey) k = "BTab";
    if (!k) return; // Printable text and IME commits arrive as input events.
    e.preventDefault();
    if (!e.repeat || !["Enter","Escape","C-c","C-d"].includes(k)) key(k);
  };
  screen.addEventListener("click", e => {
    if (e.detail > 1 || !window.getSelection()?.isCollapsed || e.button !== 0) return;
    focus();
  });
  return {reset, focus, key};
}
