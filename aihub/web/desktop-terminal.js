const terminalKeys = new Map([
  ["Tab", "\t"], ["Shift+Tab", "\x1b[Z"],
  ["PageUp", "\x1b[5~"], ["PageDown", "\x1b[6~"], ["End", "\x1b[F"],
  ["F3", "\x1bOR"], ["Enter", "\r"], ["Escape", "\x1b"],
  ["F6", "\x1b[17~"], ["Shift+F6", "\x1b[17;2~"],
  ["F10", "\x1b[21~"],
]);
const inputEncoder = new TextEncoder();
const inputPacketBytes = 4096;
const pendingInputBytes = 64 * 1024;
const closeMessages = new Map([
  ["exited", "The desktop terminal process exited."],
  ["expired", "The desktop terminal session expired."],
  ["failed", "The desktop terminal stopped after an error."],
  ["closed", "The desktop terminal was closed."],
]);
const waitForOutput = () => new Promise((resolve) => setTimeout(resolve, 150));
let assets;

function asset(tag, filename) {
  return new Promise((resolve, reject) => {
    const element = document.createElement(tag);
    element.onload = resolve;
    element.onerror = () => {
      element.remove();
      reject(new Error("The terminal renderer could not load."));
    };
    if (tag === "link") {
      element.rel = "stylesheet";
      element.href = filename;
    } else element.src = filename;
    document.head.append(element);
  });
}

function loadAssets() {
  assets ??= Promise.all([asset("link", "/xterm.css"), asset("script", "/xterm.js"), asset("script", "/xterm-addon-fit.js")])
    .catch((error) => { assets = null; throw error; });
  return assets;
}

export class DesktopTerminal {
  constructor({host, path, api, post, canSend, focusControls, onChange, retryOpenConflict}) {
    Object.assign(this, {host, path, api, post, canSend, focusControls, onChange, retryOpenConflict});
    this.controller = new AbortController();
    this.status = "Opening the desktop terminal…";
    this.inputBuffer = new Uint8Array(pendingInputBytes);
    this.queuedInput = 0;
    this.inFlightInput = 0;
    this.focusFromClick = (event) => {
      if (event.detail > 0) this.focus();
    };
    this.paste = (event) => {
      const text = event.clipboardData?.getData("text/plain");
      if (!text || !/[\r\n]/.test(text)) return;
      event.preventDefault();
      event.stopPropagation();
      this.inputNotice = "Multiline paste was not sent. Use Review draft to edit and send multiline text.";
      this.onChange();
    };
  }

  get ready() {
    return Boolean(this.id && this.lastFrame && !this.closed && !this.inputError);
  }

  get inputPending() {
    return Boolean(this.queuedInput || this.inFlightInput);
  }

  message(status) {
    this.status = status;
    this.onChange();
  }

  dimensions() {
    const {cols, rows} = this.fit.proposeDimensions() || {cols: 80, rows: 24};
    return {cols: Math.max(20, Math.min(cols, 300)), rows: Math.max(6, Math.min(rows, 100))};
  }

  async start() {
    try {
      await loadAssets();
      if (this.closed) return;
      const css = getComputedStyle(this.host);
      this.term = new window.Terminal({
        disableStdin: false,
        fontFamily: css.getPropertyValue("--mono").trim(),
        fontSize: 12,
        scrollback: 180,
        linkHandler: {activate() {}},
        theme: {background: css.backgroundColor, foreground: css.color},
      });
      this.fit = new window.FitAddon.FitAddon();
      this.term.loadAddon(this.fit);
      this.term.open(this.host);
      // This emulator owns one GUI2TUI view. Keep its alternate screen when the child restores its console.
      this.term.parser.registerCsiHandler({prefix: "?", final: "l"}, (params) =>
        params.length === 1 && [47, 1047, 1049].includes(params[0]) && this.term.buffer.active.type === "alternate");
      this.term.textarea?.setAttribute("aria-describedby", this.host.getAttribute("aria-describedby"));
      this.term.attachCustomKeyEventHandler((event) => {
        if (event.key !== "F2" || !event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey) return true;
        event.preventDefault();
        event.stopPropagation();
        if (event.type === "keydown") this.focusControls();
        return false;
      });
      this.term.onData((data) => this.enqueueInput(data));
      this.host.addEventListener("click", this.focusFromClick);
      this.host.addEventListener("paste", this.paste, true);
      const {cols, rows} = this.dimensions();
      this.term.resize(cols, rows);

      // Keep the open response so we can release its lease if the view was left meanwhile.
      const opened = await this.openLease(cols, rows);
      if (!opened && this.closed) return;
      if (typeof opened.terminal_id !== "string" || !opened.terminal_id) {
        throw new Error("The node did not return a terminal session.");
      }
      if (this.closed) { this.closeLease(opened.terminal_id); return; }
      this.id = opened.terminal_id;
      this.observeResize();
      this.message("Waiting for the first terminal frame…");
      const end = await this.readOutput();
      if (!this.closed) {
        const detail = closeMessages.get(end.close_reason) || "The desktop terminal disconnected.";
        const output = this.lastFrame ? "" : " No terminal output was received.";
        const exit = Number.isSafeInteger(end.exit_code) ? ` Exit code ${end.exit_code}.` : "";
        this.finish(detail + output + exit);
      }
    } catch (error) {
      if (!this.closed) this.finish(error.message || "The desktop terminal stopped responding.");
    }
  }

  async openLease(cols, rows) {
    try {
      return await this.post(this.path + "/open", {cols, rows});
    } catch (error) {
      if (this.closed || !this.retryOpenConflict || error.status !== 409) throw error;
      this.message("Waiting for the previous terminal to close…");
      await new Promise((resolve) => setTimeout(resolve, 600));
      if (!this.closed) return this.post(this.path + "/open", {cols, rows});
    }
  }

  async readOutput() {
    let cursor = 0;
    while (!this.closed) {
      const query = new URLSearchParams({terminal_id: this.id, cursor});
      const result = await this.api(this.path + "/read?" + query, {signal: this.controller.signal});
      if (this.closed) return;
      if (typeof result.data !== "string" || !Number.isSafeInteger(result.cursor) ||
          result.cursor < cursor || typeof result.closed !== "boolean") {
        throw new Error("The node returned an invalid terminal frame.");
      }
      const bytes = Uint8Array.from(atob(result.data), (character) => character.charCodeAt(0));
      if (result.cursor - cursor !== bytes.length) {
        throw new Error("The terminal stream lost part of a frame.");
      }
      if (bytes.length) {
        await new Promise((resolve) => this.term.write(bytes, resolve));
        if (this.closed) return;
        this.lastFrame = new Date();
        this.message("Live terminal");
      }
      cursor = result.cursor;
      if (result.closed) return result;
      if (!bytes.length) await waitForOutput();
    }
  }

  sendKey(key) {
    const data = terminalKeys.get(key);
    if (data && this.ready) this.term.input(data, true);
  }

  focus() {
    if (this.ready) this.term.focus();
  }

  enqueueInput(data) {
    if (!this.id || this.closed || this.inputError || !data) return;
    if (!this.canSend()) {
      this.pauseInput("Terminal input paused during a desktop draft operation. Unsent input was discarded.");
      return;
    }
    const wasPending = this.inputPending;
    const {read, written} = inputEncoder.encodeInto(data,
      this.inputBuffer.subarray(this.queuedInput, pendingInputBytes - this.inFlightInput));
    if (read !== data.length) {
      this.pauseInput("The terminal input queue filled. Unsent input was discarded. Check the terminal before resuming.");
      return;
    }
    this.queuedInput += written;
    const hadNotice = this.inputNotice;
    this.inputNotice = "";
    if (!wasPending) {
      this.onChange();
      this.inputTimer = setTimeout(() => this.flushInput(), 10);
    } else if (hadNotice) this.onChange();
  }

  async flushInput() {
    while (!this.closed && !this.inputError && this.queuedInput) {
      if (!this.canSend()) {
        this.pauseInput("Terminal input paused during a desktop draft operation. Unsent input was discarded.");
        break;
      }
      let length = Math.min(inputPacketBytes, this.queuedInput);
      // A packet must end before a UTF-8 continuation byte, even when split across adjacent input events.
      while (length < this.queuedInput && (this.inputBuffer[length] & 0xc0) === 0x80) length--;
      const data = btoa(String.fromCharCode(...this.inputBuffer.subarray(0, length)));
      this.inputBuffer.copyWithin(0, length, this.queuedInput);
      this.queuedInput -= length;
      this.inFlightInput = length;
      try {
        const result = await this.post(this.path + "/input", {terminal_id: this.id, data});
        if (result.ok !== true) throw new Error("The node did not confirm the input.");
      } catch {
        if (!this.closed) this.pauseInput("Could not confirm the last terminal input. Unsent input was discarded. Check the terminal before resuming.");
      } finally {
        this.inFlightInput = 0;
      }
    }
    if (!this.closed) this.onChange();
  }

  pauseInput(message) {
    clearTimeout(this.inputTimer);
    this.queuedInput = 0;
    this.inputError = message;
    this.term.options.disableStdin = true;
    this.onChange();
  }

  resumeInput() {
    if (this.closed || this.inputPending || !this.inputError || !this.canSend()) return;
    this.inputError = "";
    this.term.options.disableStdin = false;
    this.term.focus();
    this.onChange();
  }

  observeResize() {
    this.resizer = new ResizeObserver(() => {
      clearTimeout(this.resizeTimer);
      this.resizeTimer = setTimeout(() => this.resize(), 160);
    });
    this.resizer.observe(this.host);
  }

  async resize() {
    if (this.closed || this.resizing) return;
    const {cols, rows} = this.dimensions();
    if (this.term.cols === cols && this.term.rows === rows) return;
    this.resizing = true;
    try {
      await this.post(this.path + "/resize", {terminal_id: this.id, cols, rows});
      if (!this.closed) this.term.resize(cols, rows);
    } catch (error) {
      if (!this.closed) this.message(error.message || "The terminal could not be resized.");
      return;
    } finally {
      this.resizing = false;
    }
    // Fit again if the viewport changed while the previous resize was in flight.
    if (!this.closed) this.resize();
  }

  closeLease(id) {
    fetch(this.path + "/close", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({terminal_id: id}),
      keepalive: true,
    }).catch(() => {});
  }

  finish(status) {
    this.disconnect();
    this.message(status);
  }

  disconnect() {
    if (this.closed) return;
    this.closed = true;
    this.controller.abort();
    this.resizer?.disconnect();
    clearTimeout(this.resizeTimer);
    clearTimeout(this.inputTimer);
    this.queuedInput = 0;
    if (this.term) this.term.options.disableStdin = true;
    if (this.id) this.closeLease(this.id);
  }

  stop() {
    this.disconnect();
    this.host.removeEventListener("click", this.focusFromClick);
    this.host.removeEventListener("paste", this.paste, true);
    this.term?.dispose();
  }
}
