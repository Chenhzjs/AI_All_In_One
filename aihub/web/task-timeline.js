"use strict";

const TASK_TIMELINE_PAGE = 80;
const TASK_TIMELINE_UNAVAILABLE = new Set(["offline", "unavailable", "changed"]);

// A small upward scroll is deliberate. Only tolerate subpixel rounding at the end.
const chatAtEnd = chat => chat.scrollHeight - chat.scrollTop - chat.clientHeight <= 2;
const chatReaders = new WeakMap();
function resetChatReader(chat) {
  const reader = chatReaders.get(chat);
  if (!reader) return;
  reader.positions.clear();
  reader.button.hidden = true;
}

function chatReader(chat) {
  if (chatReaders.has(chat)) return chatReaders.get(chat);
  const button = document.createElement("button"), positions = new Map();
  button.type = "button";
  button.hidden = true;
  button.className = "chat-unread";
  button.setAttribute("aria-controls", chat.id);
  button.setAttribute("aria-live", "polite");
  button.innerHTML = ic("down") + "<span></span>";
  const clear = () => {
    button.hidden = true;
    for (const cursor of positions.values()) cursor.unread = 0;
  };
  button.onclick = () => { chat.scrollTop = chat.scrollHeight; clear(); };
  chat.addEventListener("scroll", () => {
    if (!button.hidden && chat.clientHeight && chatAtEnd(chat)) clear();
  }, {passive:true});
  chat.after(button);
  const reader = {positions, button, clear};
  chatReaders.set(chat, reader);
  return reader;
}

// Snapshot the reading position before replacing rows or updating a live draft.
// Absolute per-source offsets survive pagination, interleaving and tail polls.
function preserveChat(chat, pages, earlier = false) {
  const {positions, button, clear} = chatReader(chat);
  const follow = !earlier && chatAtEnd(chat);
  const top = chat.scrollTop, edge = chat.getBoundingClientRect().top;
  const anchor = !follow && $$("[data-task-message], [data-chat-index]", chat)
    .find(el => el.getBoundingClientRect().bottom > edge);
  const offset = anchor && anchor.getBoundingClientRect().top - edge;
  if (pages) {
    const current = new Set();
    for (const [id, page] of pages) {
      if (!Array.isArray(page?.messages) || page.saved || page.loaded === false) continue;
      const session = page.session;
      const key = JSON.stringify([id, session?.node, session?.id, session?.conversation_id,
        session?.conversation, page.transcript, page.messages_revision]);
      current.add(key);
      const first = page.first || 0, total = first + page.messages.length;
      const cursor = positions.get(key) || {total, unread:0};
      // Loading history lowers first without advancing total. A separate
      // participant can still receive a new reply during that request.
      if (!follow && total > cursor.total) {
        for (let i = Math.max(0, cursor.total - first); i < page.messages.length; ++i) {
          const msg = page.messages[i];
          if (msg.role === "assistant" && msg.phase !== "commentary" && msg.text?.trim()) cursor.unread++;
        }
      }
      cursor.total = total;
      positions.set(key, cursor);
    }
    for (const key of positions.keys()) if (!current.has(key)) positions.delete(key);
  }
  return (replacementKey = null) => {
    if (!chat.clientHeight) return;
    if (follow) chat.scrollTop = chat.scrollHeight;
    else if (anchor) {
      const key = anchor.dataset.taskMessage;
      const match = anchor.isConnected ? anchor : key
        ? $(`[data-task-message="${CSS.escape(replacementKey?.(key) || key)}"]`, chat)
        : $(`[data-chat-index="${anchor.dataset.chatIndex}"]`, chat);
      if (match) chat.scrollTop += match.getBoundingClientRect().top - chat.getBoundingClientRect().top - offset;
      else chat.scrollTop = top;
    } else chat.scrollTop = top;
    if (chatAtEnd(chat)) return clear();
    const count = [...positions.values()].reduce((sum, p) => sum + p.unread, 0);
    button.hidden = !count;
    const label = `${count} 条新消息`;
    if (count && button.lastChild.textContent !== label) button.lastChild.textContent = label;
  };
}

function taskTimelineTime(timestamp) {
  if (typeof timestamp === "number" && Number.isFinite(timestamp)) {
    return Math.abs(timestamp) < 1e11 ? timestamp * 1000 : timestamp;
  }
  if (typeof timestamp !== "string") return null;
  let iso = timestamp.trim().replace(/^(\d{4}-\d{2}-\d{2}) /, "$1T");
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(iso)) iso += "Z";
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? parsed : null;
}

// The timeline is indexed by real messages. Keep display-only actions separate:
// an empty since page can still update the last turn's steps or action results.
function mergeGeminiWork(previous, page, first) {
  const byTurn = new Map();
  const from = page.gemini_work_from, end = page.first + page.messages.length;
  for (const item of previous || []) {
    // A rewritten native tail may have lost all tool calls for a turn.
    if (Number.isSafeInteger(from) && item.at >= from && item.at < end) continue;
    if (item.at >= first && item.at < page.total) byTurn.set(item.at, item);
  }
  for (const item of Array.isArray(page.gemini_work) ? page.gemini_work : []) {
    if (Number.isSafeInteger(item?.at) && item.at >= first && item.at < page.total && item.id)
      byTurn.set(item.at, item);
  }
  return [...byTurn.values()];
}

class TaskTimeline {
  constructor(taskId, request, onChange = null) {
    this.taskId = taskId;
    this.request = request;
    this.onChange = onChange;
    this.sources = new Map();
    this.connections = new Map();
    this.revision = 0;
    this.merged = null;
    this.disposed = false;
  }

  setParticipants(participants) {
    if (this.disposed || !Array.isArray(participants)) return;
    const next = new Map();
    let changed = false;
    for (const participant of participants) {
      if (!participant?.id || !participant.node || !participant.session || next.has(participant.id)) continue;
      const previous = this.sources.get(participant.id);
      if (previous && previous.participant.node === participant.node && previous.participant.session === participant.session
          && previous.participant.kind === participant.kind) {
        if (JSON.stringify(previous.participant) !== JSON.stringify(participant)) changed = true;
        if (TASK_TIMELINE_UNAVAILABLE.has(participant.state)) this.#abort(previous);
        previous.participant = participant;
        next.set(participant.id, previous);
      } else {
        next.set(participant.id, {participant, messages: [], first: 0, total: 0, hasMore: false,
                                  loaded: false, state: "", error: "", pending: null, session: null});
        changed = true;
      }
    }
    for (const [id, source] of this.sources) {
      if (next.get(id) !== source) {
        this.#abort(source);
        changed = true;
      }
    }
    this.sources = next;
    if (changed) this.#changed();
  }

  setConnections(nodes) {
    if (this.disposed) return;
    const reconnected = new Set();
    for (const {name, connected_at} of nodes) {
      if (!Number.isFinite(connected_at)) continue;
      if (this.connections.has(name) && this.connections.get(name) !== connected_at) reconnected.add(name);
      this.connections.set(name, connected_at);
    }
    let changed = false;
    for (const source of this.sources.values()) {
      if (!reconnected.has(source.participant.node)) continue;
      this.#abort(source);
      // Keep the verified history visible until the new node supplies a fresh page.
      source.loaded = false;
      source.state = "";
      source.error = "";
      changed = true;
    }
    if (changed) this.#changed();
  }

  dispose() {
    this.disposed = true;
    for (const source of this.sources.values()) this.#abort(source);
    this.sources.clear();
    this.merged = null;
  }

  #abort(source) {
    source.pending?.controller.abort();
    source.pending = null;
  }

  #changed() {
    this.revision++;
    this.merged = null;
    this.onChange?.(this.snapshot());
  }

  snapshot() {
    if (!this.merged) {
      const ordered = [];
      for (const {participant, messages, first} of this.sources.values()) {
        const times = messages.map((message) => taskTimelineTime(message.ts));
        // Tool records without timestamps stay with their turn. Transcript order breaks ties.
        let time = times.find((value) => value !== null) ?? -Infinity;
        for (const [offset, message] of messages.entries()) {
          if (times[offset] !== null) time = Math.max(time, times[offset]);
          const index = first + offset;
          ordered.push({time, id: participant.id, index, message, participant});
        }
      }
      ordered.sort((a, b) => a.time !== b.time ? a.time - b.time : a.id === b.id ? a.index - b.index : a.id < b.id ? -1 : 1);
      this.merged = ordered.map(({id, index, message, participant}) => ({
        ...message, taskKey: `${id}:${index}`, taskIndex: index, taskParticipant: participant,
      }));
    }
    const sources = [...this.sources.values()].map(({participant, loaded, state, error, hasMore, session, gemini_work,
                                                    question, screen_hash, first, messages, revision, transcript}) => ({
      participant, loaded, error, hasMore, session, gemini_work, question, screen_hash, first, messages,
      messages_revision:revision, transcript,
      state: TASK_TIMELINE_UNAVAILABLE.has(participant.state) ? participant.state : state || participant.state,
    }));
    const unavailable = sources.filter((source) => source.error || TASK_TIMELINE_UNAVAILABLE.has(source.state));
    return {messages: this.merged, sources, unavailable: unavailable.map(({participant}) => participant),
            hasMore: sources.some((source) => source.loaded && source.hasMore && !TASK_TIMELINE_UNAVAILABLE.has(source.state)),
            loading: sources.some((source) => !source.loaded && !unavailable.includes(source)), revision: this.revision};
  }

  poll() { return this.#load(false); }
  earlier() { return this.#load(true); }

  async #load(earlier) {
    await Promise.all([...this.sources.values()].map((source) => this.#read(source, earlier)));
    return this.snapshot();
  }

  async #read(source, earlier) {
    const {participant} = source;
    if (this.disposed || this.sources.get(participant.id) !== source || TASK_TIMELINE_UNAVAILABLE.has(participant.state)
        || (earlier && (!source.loaded || !source.hasMore))) return;
    if (source.pending) {
      if (!earlier || source.pending.earlier) return source.pending.promise;
      await source.pending.promise;
      return this.#read(source, true);
    }
    const pending = {controller: new AbortController(), earlier};
    source.pending = pending;
    pending.promise = this.#fetchPage(source, pending);
    return pending.promise;
  }

  async #fetchPage(source, pending) {
    const {participant, loaded, first, total} = source;
    const {controller, earlier} = pending;
    const limit = loaded ? TASK_TIMELINE_PAGE : Math.max(TASK_TIMELINE_PAGE, source.messages.length);
    const query = new URLSearchParams({task_id: this.taskId, participant: participant.id, screen: "0", limit});
    if (earlier) query.set("before", first);
    else if (loaded) query.set("since", total);
    const path = `/api/nodes/${encodeURIComponent(participant.node)}/sessions/${encodeURIComponent(participant.session)}?${query}`;
    const current = () => !this.disposed && this.sources.get(participant.id) === source && source.pending === pending;
    let changed = false;
    try {
      const page = await this.request(path, {signal: controller.signal});
      if (!current()) return;
      const messages = page?.messages;
      if (page?.session?.id !== participant.session || (page.session.node && page.session.node !== participant.node)
          || !Array.isArray(messages) || !messages.every((message) => typeof message?.text === "string")
          || !Number.isSafeInteger(page.first) || !Number.isSafeInteger(page.total) || page.first < 0
          || page.first + messages.length > page.total || (!earlier && page.first + messages.length !== page.total)) {
        throw new Error("This participant did not return a verified message history.");
      }
      if (participant.agent === "agy" && !participant.isolation_id) {
        const same = loaded && source.revision === page.messages_revision && source.transcript === page.transcript;
        if (loaded && !same && (earlier || page.first === total && total > 0)) {
          // Drop the old cursor before the next poll. Do not join different native logs.
          Object.assign(source, {first:0, total:0, messages:[], loaded:false, hasMore:false, gemini_work:[]});
          changed = true;
          return;
        }
        source.revision = page.messages_revision;
        source.transcript = page.transcript;
        if (!earlier || page.first + messages.length === first) {
          const append = same && !earlier && page.first === total;
          source.gemini_work = mergeGeminiWork(earlier || append ? source.gemini_work : [], page, append ? first : page.first);
        }
      }
      changed = !source.loaded || Boolean(source.error) || source.state !== page.state
        || JSON.stringify(source.session) !== JSON.stringify(page.session);
      if (!earlier) {
        const hash = page.question && page.screen_hash;
        changed ||= hash !== source.screen_hash;
        source.question = page.question;
        source.screen_hash = hash;
      }
      source.loaded = true;
      source.error = "";
      source.state = page.state;
      source.session = page.session;
      if (earlier) {
        const contiguous = page.first + messages.length === first;
        const hasMore = contiguous && page.has_more === true && page.first < first;
        changed ||= hasMore !== source.hasMore || (contiguous && messages.length > 0);
        source.hasMore = hasMore;
        if (contiguous) {
          source.first = page.first;
          source.messages = [...messages, ...source.messages];
        }
      } else if (!loaded || page.first !== total) {
        Object.assign(source, {first: page.first, total: page.total, messages, hasMore: page.has_more === true});
        changed = true;
      } else if (messages.length) {
        source.messages.push(...messages);
        source.total = page.total;
        changed = true;
      }
    } catch (error) {
      if (!current()) return;
      const message = error?.message || "This participant’s history is unavailable.";
      changed = source.error !== message;
      source.error = message;
    } finally {
      if (current()) {
        source.pending = null;
        if (changed) this.#changed();
      }
    }
  }
}
