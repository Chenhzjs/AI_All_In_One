"use strict";

const TASK_TIMELINE_PAGE = 80;
const TASK_TIMELINE_UNAVAILABLE = new Set(["offline", "unavailable", "changed"]);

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
    const sources = [...this.sources.values()].map(({participant, loaded, state, error, hasMore, session}) => ({
      participant, loaded, error, hasMore, session,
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
      changed = !source.loaded || Boolean(source.error) || source.state !== page.state
        || JSON.stringify(source.session) !== JSON.stringify(page.session);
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
