"use strict";

// The terminal canvas is dark in both themes. Use its own ANSI palette.
const terminalPalette = [
  "#202630", "#f47982", "#8bd49c", "#eac580", "#7ca9ff", "#c49bf5", "#6ed5da", "#c9d1dc",
  "#8995a8", "#ff9ca4", "#a7efb0", "#ffe2a3", "#abcaff", "#e1b4ff", "#99ebef", "#f8fafc"
];
function terminalColor(index) {
  if (!Number.isInteger(index) || index < 0 || index > 255) return;
  if (index < 16) return terminalPalette[index];
  if (index >= 232) {
    const gray = 8 + 10 * (index - 232);
    return "rgb(" + [gray, gray, gray].join(",") + ")";
  }
  const cube = [0, 95, 135, 175, 215, 255];
  return "rgb(" + [36, 6, 1].map(step => cube[Math.floor((index - 16) / step) % 6]).join(",") + ")";
}

function applyTerminalCodes(style, sequence) {
  const codes = sequence.replace(/::/g, ":").split(/[;:]/).map(Number);
  for (let i = 0; i < codes.length; i++) {
    const n = codes[i];
    if (n === 0) style = {};
    else if (n === 1) style.bold = true;
    else if (n === 2) style.dim = true;
    else if (n === 22) style.bold = style.dim = false;
    else if (n === 3 || n === 23) style.italic = n === 3;
    else if (n === 4 || n === 24) style.line = n === 4;
    else if (n === 7 || n === 27) style.reverse = n === 7;
    else if (n === 9 || n === 29) style.strike = n === 9;
    else if (n === 39) delete style.fg;
    else if (n === 49) delete style.bg;
    else if (n >= 30 && n <= 37) style.fg = terminalColor(n - 30);
    else if (n >= 40 && n <= 47) style.bg = terminalColor(n - 40);
    else if (n >= 90 && n <= 97) style.fg = terminalColor(n - 90 + 8);
    else if (n >= 100 && n <= 107) style.bg = terminalColor(n - 100 + 8);
    else if (n === 38 || n === 48 || n === 58) {
      const mode = codes[++i];
      let color;
      if (mode === 5) color = terminalColor(codes[++i]);
      else if (mode === 2) {
        const rgb = codes.slice(i + 1, i + 4);
        i += 3;
        if (rgb.length === 3 && rgb.every(v => v >= 0 && v <= 255)) color = "rgb(" + rgb.join(",") + ")";
      }
      if (color && n !== 58) style[n === 38 ? "fg" : "bg"] = color;
    }
  }
  return style;
}

function renderTerminalScreen(screen, plain, ansi) {
  // Only style known text. Never interpret terminal content as HTML or links.
  const sgr = /\x1b\[([0-9;:]{0,96})m/g;
  if (!ansi || typeof ansi !== "string" || ansi.length > 512000 || ansi.replace(sgr, "") !== plain) {
    screen.textContent = plain;
    return;
  }
  const fragment = document.createDocumentFragment();
  let style = {}, offset = 0, count = 0;
  function append(text) {
    if (!text) return;
    let {fg, bg} = style;
    if (style.reverse) [fg, bg] = [bg || "var(--term-bg)", fg || "var(--term-fg)"];
    if (!fg && !bg && !style.bold && !style.dim && !style.italic && !style.line && !style.strike) {
      fragment.append(text);
      return;
    }
    const span = document.createElement("span");
    if (fg) span.style.color = fg;
    if (bg) span.style.backgroundColor = bg;
    if (style.bold) span.style.fontWeight = "bold";
    if (style.dim) span.style.opacity = "0.75";
    if (style.italic) span.style.fontStyle = "italic";
    if (style.line || style.strike)
      span.style.textDecoration = [style.line && "underline", style.strike && "line-through"].filter(Boolean).join(" ");
    span.textContent = text;
    fragment.append(span);
  }
  for (const match of ansi.matchAll(sgr)) {
    if (++count > 12000) { screen.textContent = plain; return; }
    append(ansi.slice(offset, match.index));
    style = applyTerminalCodes(style, match[1]);
    offset = match.index + match[0].length;
  }
  append(ansi.slice(offset));
  screen.replaceChildren(fragment);
}

// tmux screen snapshots stay selectable. Only this focused input owns keystrokes.
function terminalKeyboard() {
  const screen = $("#screen"), input = $("#terminal-input");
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
    clearInput();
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
      if (sessionIsolation()) return stop("Send text to isolated agents in task chat or from the chat icon in Agents.");
      if (body.text.length > 4096 || /[\p{Cc}\p{Cs}\u2028\u2029]/u.test(body.text))
        return stop("Type one line at a time. Use task chat or the chat icon in Agents for longer messages.");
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
    if (!channel) focus();
  };
  function clearInput() {
    composing = false;
    input.classList.remove("composing");
    input.value = "";
  }
  input.onblur = clearInput;
  // Chromium's last input can still be marked as composing. Listen for the
  // actual end event and drain the textarea once, even without another input.
  input.addEventListener("compositionstart", () => {
    composing = true;
    input.classList.add("composing");
  });
  input.addEventListener("compositionend", e => {
    if (!composing) return;
    if (e.data === "") return clearInput();
    composing = false;
    input.classList.remove("composing");
    queueMicrotask(flush);
  });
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
      $("#back").focus({preventScroll:true});
      return;
    }
    if (e.metaKey || e.altKey) return;
    let k = names[e.key];
    if (e.ctrlKey) {
      if (e.shiftKey || !/^[acdeklortuw]$/i.test(e.key)) return;
      k = "C-" + e.key.toLowerCase();
    } else if (k === "Tab" && e.shiftKey) k = "BTab";
    // Preserve the former choice buttons without enabling raw text or paste in isolation.
    else if (sessionIsolation() && /^[123yn]$/.test(e.key)) k = e.key;
    if (!k) return; // Printable text and IME commits arrive as input events.
    e.preventDefault();
    if (!e.repeat || !["Enter","Escape","C-c","C-d","1","2","3","y","n"].includes(k)) key(k);
  };
  screen.addEventListener("click", e => {
    if (e.detail > 1 || !window.getSelection()?.isCollapsed || e.button !== 0) return;
    focus();
  });
  return {reset, focus};
}
