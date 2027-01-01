"use strict";
/* AIHub web app — vanilla JS, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const LS = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };
const narrowTasks = matchMedia("(max-width: 900px)");
const taskModeKey = () => narrowTasks.matches ? "aihub.mobileBoard" : "aihub.board";
const preferredTaskMode = () => LS.get(taskModeKey(), narrowTasks.matches ? "list" : "board");
const state = {
  nodes: [], sessions: [], tasks: [], projects: [], handoffs: [], stats: [], memory: [],
  route: "", cur: null, project: LS.get("aihub.project", ""), mode: preferredTaskMode(),
  taskId: null, panel: null, taskPanelExpanded: false, ptab: "comments", states: {}, openTools: new Set(), keysOn: false, read: null, lastKey: "",
  sessionTaskId: "", sessionTaskMemberId: "", sessionTaskExplicitMember: false, taskTimeline: null,
  taskPanelEpoch: 0, sessionReadView: "", sessionReadTicket: 0,
  nativeChatReady: false, nativeChatInvalid: false, nativeChatError: "",
  files: [], poll: null, editingDesc: false, humanActionRequests: new Set(), conversationResumes: new Set(), desktopReopens: new Set(),
};

/* ---------- icons (24px, stroke) ---------- */
const P = {
  usage: "M3 3v18h18M8 16v-5M13 16V5M18 16V8",
  refreshUsage: "M20 11a8 8 0 1 0-2 6M20 4v7h-7",
  discuss: "M9 4a3 3 0 1 0 6 0 3 3 0 0 0-6 0M2 17a3 3 0 1 0 6 0 3 3 0 0 0-6 0M16 17a3 3 0 1 0 6 0 3 3 0 0 0-6 0M3 12a9 9 0 0 1 4-7.5M17 4.5a9 9 0 0 1 4 7.5M9 20.5a9 9 0 0 0 6 0",
  crown: "M3 6l5 4 4-7 4 7 5-4-2 11H5L3 6M6 21h12",
  pause: "M8 5v14M16 5v14",
  shield: "M12 2l8 3v6c0 5.5-4.2 9-8 11-3.8-2-8-5.5-8-11V5zM8.5 11.5L11 14l4.5-5",
  more: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
  plus: "M12 5v14M5 12h14", search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  home: "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
  folder: "M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2h7.5A2.5 2.5 0 0 1 21 9.5v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5z",
  tasks: "M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zM8 12l3 3 5-6",
  layers: "M12 3 3 8l9 5 9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5",
  brain: "M9 4a3 3 0 0 0-3 3v.2A3 3 0 0 0 4 10a3 3 0 0 0 1 2.2A3 3 0 0 0 6 17a3 3 0 0 0 3 3 3 3 0 0 0 3-3V7a3 3 0 0 0-3-3zM15 4a3 3 0 0 1 3 3v.2a3 3 0 0 1 2 2.8 3 3 0 0 1-1 2.2A3 3 0 0 1 18 17a3 3 0 0 1-3 3 3 3 0 0 1-3-3",
  cube: "M12 2.5 20.5 7v10L12 21.5 3.5 17V7zM3.5 7 12 11.5 20.5 7M12 11.5v10",
  drive: "M4 14h16M4 14l2.5-8h11l2.5 8v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2zM8 17h.01",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
  menu: "M4 6h16M4 12h16M4 18h16", down: "M6 9l6 6 6-6", bell: "M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0",
  back: "M15 18l-6-6 6-6", chev: "M9 6l6 6-6 6", right: "M5 12h14M13 6l6 6-6 6", x: "M18 6 6 18M6 6l12 12",
  expand: "M14 4h6v6M20 4l-6 6M4 14v6h6M4 20l6-6", restore: "M20 4l-6 6M14 4v6h6M4 20l6-6M4 14h6v6",
  chat: "M20 12a8 8 0 0 1-11.6 7.1L4 20l.9-4.4A8 8 0 1 1 20 12z", terminal: "M4 17l6-5-6-5M12 19h8",
  handoff: "M4 8h13l-3.5-3.5M20 16H7l3.5 3.5",
  clip: "M20.5 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.2-8.2a3.3 3.3 0 0 1 4.7 4.7l-8.2 8.2a1.7 1.7 0 0 1-2.4-2.4l7.5-7.5",
  keyboard: "M4 6h16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2zM6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10",
  send: "M12 19V5M5.5 11.5 12 5l6.5 6.5", send2: "M4 12 20 4l-4 16-4-7zM12 13l8-9",
  upload: "M12 15V4M7 9l5-5 5 5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3", download: "M12 4v11M7 10l5 5 5-5M4 20h16",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5",
  codeFile: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M10.5 12l-2 2 2 2m3-4 2 2-2 2",
  textFile: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M9 12h6m-6 4h4",
  patchFile: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M9.5 14h5M12 11.5v5",
  zipFolder: "M2 18.5V6a2 2 0 0 1 2-2h5l2 2h9a2 2 0 0 1 2 2v10.5z",
  zipFront: "M1 10a2 2 0 0 1 2-2h18a2 2 0 0 1 2 2l-1 9a2 2 0 0 1-2 1.7H4A2 2 0 0 1 2 19z",
  zipTeeth: "M15 8.4h1m0 1.5h1m-2 1.5h1m0 1.5h1m-2 1.6h2l.5 2.5a.7.7 0 0 1-.7.85h-1.6a.7.7 0 0 1-.7-.85z",
  image: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM21 15l-5-5L5 21",
  tool: "M14.7 6.3a4 4 0 0 0-5.4 5.4L3.5 17.5a1.8 1.8 0 0 0 2.5 2.5l5.8-5.8a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.3-.4-.4-2.3z",
  server: "M5 4h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM5 13h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2zM7 7.5h.01M7 16.5h.01",
  laptop: "M5 5h14a1 1 0 0 1 1 1v9H4V6a1 1 0 0 1 1-1zM2 19h20",
  windows: "M3 5.5 10.5 4.4V11H3zM13 4.1 21 3v8h-8zM3 13h7.5v6.6L3 18.5zM13 13h8v8l-8-1.1z",
  app: "M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM3 9h18M6.5 6.5h.01M9 6.5h.01",
  check: "M20 6 9 17l-5-5", alert: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 8v5M12 16h.01",
  bolt: "M13 2 4.5 13.5H11L10 22l8.5-11.5H12z", flag: "M5 21V4M5 4h11l-2 4 2 4H5",
  cal: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM3 10h18M8 3v4M16 3v4",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0", board: "M4 4h6v16H4zM14 4h6v10h-6z", list: "M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2", edit: "M4 20h4L19 9l-4-4L4 16zM14 6l4 4", trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  sparkle: "M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6L4.5 10.5l5.6-1.9z",
  claude: "M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4",
  codex: "M12 2.5l8.2 4.75v9.5L12 21.5l-8.2-4.75v-9.5zM8.5 10l2.5 2-2.5 2M12.5 14.5h3",
  gemini: "M12 2.5c.7 5 4.5 8.8 9.5 9.5-5 .7-8.8 4.5-9.5 9.5-.7-5-4.5-8.8-9.5-9.5 5-.7 8.8-4.5 9.5-9.5z",
  gpt: "M12 3a4 4 0 0 1 3.9 3.1A4 4 0 0 1 20 12a4 4 0 0 1-2.2 3.6A4 4 0 0 1 12 21a4 4 0 0 1-3.9-3.1A4 4 0 0 1 4 12a4 4 0 0 1 2.2-3.6A4 4 0 0 1 12 3zM9 9.5l3-1.7 3 1.7v3.5l-3 1.7-3-1.7z",
};
const svg = (n) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[n] || P.sparkle}"/></svg>`;
const ic = (n, cls = "") => `<i data-i="${n}"${cls ? ` class="${cls}"` : ""}>${svg(n)}</i>`;
function hydrateIcons(root = document) { for (const el of $$("i[data-i]:empty", root)) el.innerHTML = svg(el.dataset.i); }

/* ---------- helpers ---------- */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const base = (p) => String(p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;
const sid = (s) => `/api/nodes/${encodeURIComponent(s.node)}/sessions/${encodeURIComponent(s.id)}`;
const sameS = (a, b) => a && b && a.id === b.id && a.node === b.node;
const fmtSize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
const fsUrl = (rel) => "/fs/" + rel.split("/").map(encodeURIComponent).join("/");
let fileReadId = 0;
const freshFileQuery = () => "?v=" + Date.now().toString(36) + "-" + ++fileReadId;
const freshFileUrl = rel => fsUrl(rel) + freshFileQuery();
const sessHash = (n, id, task = "", participant = "") => `#s/${encodeURIComponent(n)}/${encodeURIComponent(id)}${task ? "?task=" + encodeURIComponent(task) : ""}${task && participant ? "&participant=" + encodeURIComponent(participant) : ""}`;
const taskDetailHash = (id) => `#tasks?task=${encodeURIComponent(id)}`;
const taskPageHash = (id) => `#t/${encodeURIComponent(id)}`;
const taskMemberMatches = (member, session) => member && member.node === session?.node && member.session === session?.id;
// A pane can change on resume. Only the hub can attest that two panes belong to the same conversation.
// Keep taskMemberMatches strict for reads, input and sends.
const taskMemberContinues = (member, node, id) => member.node === node && (member.session === id
  || (member.kind === "tmux" && Array.isArray(member.previous_sessions) && member.previous_sessions.includes(id)));
// During a restart the old pane may already be gone while the hub still holds its send lock.
const pendingTaskRestart = member => member?.state === "changed" && member.delivery?.state === "pending";
const taskMemberHasHistory = member => member?.history_available === true &&
  (TASK_TIMELINE_UNAVAILABLE.has(member.state) || member.state === "starting");
const taskMemberHistoryOnly = member => taskMemberHasHistory(member) && !pendingTaskRestart(member);
function resolveTaskMember(members, node, id, participant) {
  const matches = members?.filter(m => (!participant || m.id === participant) && taskMemberContinues(m, node, id));
  const member = matches?.length === 1 && matches[0];
  return member && (member.state !== "changed" || pendingTaskRestart(member) || taskMemberHasHistory(member)) ? member : null;
}
function selectSessionMember(task, member) {
  state.sessionTaskMemberId = member.id;
  state.sessionTaskExplicitMember = true;
  const hash = sessHash(member.node, member.session, task, member.id);
  if (location.hash !== hash) {
    history.replaceState(history.state, "", hash);
    state.route = `s/${member.node}/${member.session}`;
    if (state.taskTimeline) state.taskTimeline.hash = hash;
  }
}
function returnToTask(id, error) {
  toast(error || "This chat link has changed. Choose a chat from the task.", true);
  location.replace(taskPageHash(id));
}
const sessionTaskMember = (session = state.cur) => state.sessionTaskMemberId && taskGroups.get(state.sessionTaskId)?.participants
  ?.find((member) => member.id === state.sessionTaskMemberId && taskMemberMatches(member, session));
const sessionTask = (session = state.cur) => state.tasks.find((t) => t.id === state.sessionTaskId
  && (state.taskTimeline?.taskId === t.id || (state.sessionTaskExplicitMember ? sessionTaskMember(session)
    : t.assignee_node === session?.node && t.assignee_session === session?.id)));
const namedTaskChat = (session = state.cur) => {
  const task = !state.sessionTaskMemberId && session?.kind === "tmux" && sessionTask(session);
  return task?.assignee_conversation ? task : null;
};
function taskChatParams(session, params = new URLSearchParams()) {
  if (state.sessionTaskId && state.sessionTaskMemberId) {
    params.set("task_id", state.sessionTaskId);
    params.set("participant", state.sessionTaskMemberId);
  } else {
    const task = namedTaskChat(session);
    if (task) params.set("task_id", task.id);
  }
  return params;
}
const taskChatUrl = (session, action) => {
  const query = taskChatParams(session).toString();
  return sid(session) + action + (query ? "?" + query : "");
};
const toSec = (v) => typeof v === "number" ? v : v ? (Date.parse(String(v).replace(" ", "T")) / 1000 || 0) : 0;
function ago(v, suffix = "") {
  const sec = toSec(v); if (!sec) return "";
  const d = Date.now() / 1000 - sec;
  if (d < 60) return "just now";
  return (d < 3600 ? `${Math.floor(d / 60)} min` : d < 86400 ? `${Math.floor(d / 3600)} h` : `${Math.floor(d / 86400)} d`) + suffix;
}
const fmtDue = (d) => { if (!d) return ""; const t = new Date(d + "T00:00"); return isNaN(t) ? d : t.toLocaleDateString("en-US", { month: "short", day: "numeric", year: t.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined }); };

const AGENTS = {
  claude: { label: "Claude Code", c: "#d97757", i: "claude" }, codex: { label: "Codex", c: "#3b5bdb", i: "codex" },
  agy: { label: "Gemini", c: "#4285f4", i: "gemini" },
  gemini: { label: "Gemini CLI", c: "#4285f4", i: "gemini" }, aider: { label: "Aider", c: "#14b8a6", i: "terminal" },
  opencode: { label: "opencode", c: "#f59e0b", i: "terminal" }, "cursor-agent": { label: "Cursor Agent", c: "#6b7280", i: "terminal" },
  qwen: { label: "Qwen Code", c: "#7c3aed", i: "terminal" }, amp: { label: "Amp", c: "#ef4444", i: "terminal" },
};
const CLI_CHATS = new Set(["claude", "codex", "agy"]);
const capitalized = (part) => part.charAt(0).toUpperCase() + part.slice(1);
function modelLabel(model, opts) {
  const display = opts?.model_labels?.[model];
  const label = typeof display === "string" && display ? display : model;
  if (/^gemini-/.test(label)) return label.split("-").map(capitalized).join(" ");
  return label.replace(/^gpt-([\d.]+)-([a-z]+)$/i, (_, version, name) => `GPT-${version} ${capitalized(name)}`);
}
const effortLabel = (value) => value === "xhigh" ? "Extra high" : capitalized(value);
function agentInfo(s) {
  const a = String((s && typeof s === "object" ? s.agent : s) || "");
  if (AGENTS[a]) return { ...AGENTS[a], sub: "Terminal" };
  const byLabel = Object.values(AGENTS).find((x) => x.label === a);
  if (byLabel) return { ...byLabel, sub: "Terminal" };
  if (s?.kind === "gui" || /chatgpt|claude|gemini|antigravity|cursor|copilot/i.test(a)) {
    if (/chatgpt|openai/i.test(a)) return { label: a, c: "#10a37f", i: "gpt", sub: "App" };
    if (/claude/i.test(a)) return { label: a, c: "#d97757", i: "claude", sub: "App" };
    if (/gemini|antigravity/i.test(a)) return { label: a, c: "#4285f4", i: "gemini", sub: "App" };
    return { label: a, c: "#7c6cf2", letter: a.trim()[0]?.toUpperCase() || "A", sub: "App" };
  }
  return { label: a || "shell", c: "#8a8b90", i: "terminal", sub: "Terminal" };
}
function avatar(s, cls = "") { const a = agentInfo(s); return `<span class="avatar ${cls}" style="--c:${a.c}" title="${esc(a.label)}">${a.i ? ic(a.i) : esc(a.letter)}</span>`; }
const osIcon = (os) => os === "macos" ? "laptop" : os === "windows" ? "windows" : "server";
const osName = (os) => ({ macos: "macOS", windows: "Windows", linux: "Linux" }[os] || os);
const nodeOsName = (node) => node.os === "linux" && typeof node.windows_host_powershell === "string" && node.windows_host_powershell.trim()
  ? "WSL (Linux)" : osName(node.os);
const STATE_LABEL = { starting: "Starting", busy: "Agent working", attention: "Needs input", idle: "Idle" };
const STATUS = [["todo", "Todo"], ["in_progress", "In Progress"], ["review", "Review"], ["done", "Done"]];
const stLabel = (s) => (STATUS.find((x) => x[0] === s) || [s, s])[1];
const PRANK = { high: 0, medium: 1, low: 2 };
const agentsRunning = () => state.sessions.filter((s) => !s.error && s.is_agent);
const sessState = (s) => state.states[s.node + "|" + s.id] || s.state || "idle";

function memberTerminal(m) {
  const pane = /^tmux:(%\d+)$/.exec(m.session || "");
  return agentInfo(m).label + (pane ? " " + pane[1] : "");
}
function memberName(m) {
  if (m.handle || m.custom_label) return m.handle || m.custom_label;
  // Auto-generated pane labels are long and often share the same prefix.
  const generated = /^(?:aihub-task-|(?:codex|claude|agy)-c\d+-|t-\d+-)/i;
  return m.label && !generated.test(m.label) && m.label !== agentInfo(m).label ? m.label : memberTerminal(m);
}
function memberDisplay(m) {
  return [memberName(m), m.role].filter(Boolean).join(" · ");
}
function memberMarkup(m) {
  return esc(memberName(m)) + (m.role ? `<span class="agent-role"> · ${esc(m.role)}</span>` : "");
}

// A role is local to its task. Never borrow an alias from an unrelated binding.
function runningIdentity(s) {
  const identities = s.task_identities || {};
  const [view, id] = state.route.split("/");
  const task = view === "s" ? state.sessionTaskId : ["t", "discuss"].includes(view) ? id : "";
  const keys = Object.keys(identities);
  const scope = keys.includes(task) ? task : keys.length === 1 ? keys[0] : "";
  return { ...identities[scope], task: scope, agent: s.agent, session: s.id };
}
const runningName = s => memberDisplay(runningIdentity(s));
function runningTasks(s) {
  const ids = new Set(s.task_ids || []);
  for (const t of state.tasks) if (t.assignee_node === s.node && t.assignee_session === s.id) ids.add(t.id);
  // A new task's pane has a name before its first transcript can be linked.
  const launch = /^(t-\d+)-.+-[a-f0-9]{4,}:\d+\.\d+$/i.exec(s.name || "");
  if (s.kind === "tmux" && !ids.size && launch) ids.add(launch[1].toUpperCase());
  return [...ids];
}
function runningTaskLabel(s) {
  const ids = runningTasks(s);
  if (ids.length !== 1) return ids.join(", ");
  const task = state.tasks.find(t => t.id === ids[0]);
  return [ids[0], task?.title].filter(Boolean).join(" · ");
}
function runningModel(s) {
  return [s.model && modelLabel(s.model), s.effort && effortLabel(s.effort), s.fast_active && "Fast"].filter(Boolean).join(" ");
}
function runningFolder(s) {
  const path = s.cwd || "";
  const root = state.nodes.find(n => n.name === s.node)?.workspace?.replace(/[\\/]+$/, "");
  return root && path.startsWith(root + "/") ? path.slice(root.length + 1) : path;
}
const waitingForChat = s => s.kind === "tmux" && CLI_CHATS.has(s.agent) && !s.transcript;

/* ---------- api ---------- */
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts });
  if (r.status === 401) { showLogin(); throw new Error("Signed out"); }
  // Behind an authenticating proxy (e.g. OpenNG in front of the hub) an expired session redirects API calls to its login
  // page; reload so the browser shows that page instead of failing on HTML.
  if (r.redirected && new URL(r.url).pathname.startsWith("/ng-cgi/")) { location.reload(); throw new Error("Signed out"); }
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const error = new Error((body && body.error) || body || r.statusText);
    error.status = r.status;
    error.delivery = body?.delivery;
    error.upload = body?.upload;
    throw error;
  }
  if (body?.memory_status === "active") toast("Saved to Memory");
  if (body?.memory_status === "pending") toast("Suggestion added to Memory for review");
  if (body?.memory_status === "skipped") toast("Message sent. Memory wasn’t saved. Use a single short preference without sensitive details and check the project scope.", true);
  if (body?.memory_status === "unavailable") toast("Message sent. Could not save memory.", true);
  return body;
}
const send = (method, path, data) => api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
const post = (p, d) => send("POST", p, d);
function toast(msg, bad = false, pending = false) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : "");
  t.innerHTML = ic(bad ? "alert" : pending ? "clock" : "check") + `<span>${esc(msg)}</span>`;
  $("#toasts").append(t);
  setTimeout(() => t.remove(), bad || pending ? 6000 : 3200);
  return t;
}

/* ---------- markdown ---------- */
// Resolve local links from the message's own session, even in multi-agent timelines.
function taskFileDir(task) {
  return task?.project ? "projects/" + task.project : task ? "" : null;
}
function chatFileDir(session, task, node = session?.node) {
  const root = state.nodes.find(n => n.name === node)?.workspace?.replace(/[\\/]+$/, "").replaceAll("\\", "/");
  const cwd = session?.cwd?.replaceAll("\\", "/").replace(/\/+$/, "");
  if (!root || !cwd) return taskFileDir(task);
  return cwd === root ? "" : cwd.startsWith(root + "/") ? cwd.slice(root.length + 1) : null;
}
function fileLink(path, dir) {
  if (!path || /[\u0000-\u001f\\]/.test(path) || path.startsWith("//")) return null;
  const parts = path.match(/^([^?#]*)(?:\?[^#]*)?(?:#(.*))?$/);
  if (!parts || !parts[1]) return null;
  let dest, fragment;
  try {
    dest = decodeURIComponent(parts[1]);
    fragment = decodeURIComponent(parts[2] || "");
  } catch { return null; }
  if (dest.startsWith("file:///")) dest = dest.slice(7);
  if (/^[a-z][\w+.-]*:|^\/\/|[\u0000-\u001f\\]/i.test(dest)) return null;
  if (dest.startsWith("/fs/")) {
    dest = dest.slice(4); dir = "";
  } else if (dest.startsWith("/")) {
    const workspace = state.nodes.map(n => n.workspace?.replace(/\/+$/, "")).filter(Boolean)
      .find(root => dest.startsWith(root + "/"));
    if (!workspace) return null;
    dest = dest.slice(workspace.length + 1); dir = "";
  }
  if (typeof dir !== "string") return null;
  const stack = [];
  for (const part of (dir + "/" + dest).split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") { if (!stack.length) return null; stack.pop(); }
    else stack.push(part);
  }
  if (!stack.length || stack.some(p => p.startsWith("."))) return null;
  return filePreviewHash(stack.join("/"), fragment);
}

function inline(s, dir = null, images = null) {
  // Format plain text only. Never run emphasis or URL matching over generated attributes.
  const tokens = [];
  const save = html => "\u0000" + (tokens.push(html) - 1) + "\u0000";
  const restore = text => text.replace(/\u0000(\d+)\u0000/g, (_, i) => tokens[i]);
  const style = text => esc(text)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?=[^*\w]|$)/g, "$1<em>$2</em>")
    .replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  function anchor(target, label, embed = false) {
    if (/^https?:\/\//i.test(target)) {
      let url;
      try { url = new URL(target); } catch { return null; }
      return '<a href="' + esc(url.href) + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
    }
    // Never fetch a remote image. Gemini files need an exact, server-issued
    // reference from this reply. Workspace images keep their normal preview.
    const ref = images && Object.hasOwn(images, target) && images[target];
    const signed = typeof ref === "string" && ref.startsWith("/api/chat-image?");
    const url = signed ? ref : fileLink(target, dir);
    if (!url) return null;
    const rel = signed ? new URLSearchParams(ref.split("?")[1]).get("name")
      : new URLSearchParams(url.slice("#preview?".length)).get("path");
    if (rel && /\.(png|jpe?g|gif|webp)$/i.test(rel)) {
      const name = base(rel), src = signed ? ref : fsUrl(rel);
      return `<a class="md-picture${embed ? " embedded" : ""}" href="${esc(url)}" ${signed ? "data-chat-image" : "data-workspace-link"} title="${esc(name)}">
        <img src="${esc(src)}" loading="lazy" decoding="async" alt=""><span>${label || esc(name)}</span></a>`;
    }
    if (signed) return null;
    return '<a href="' + esc(url) + '" data-workspace-link>' + label + '</a>';
  }
  s = String(s).replaceAll("\u0000", "�").replace(/`([^`\n]+)`/g, (_, c) => save("<code>" + esc(c) + "</code>"));
  s = s.replace(/(!?)\[([^\]\n]*)\]\((<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)/g, (all, bang, label, raw) => {
    const target = raw.trim().replace(/\s+"[^"]*"$/, "").replace(/^<(.+)>$/, "$1");
    if (target.includes("\u0000")) return all;
    const link = anchor(target, restore(style(label)) || esc(base(target)), !!bang);
    return link ? save(link) : save(restore(esc(all)));
  });
  s = s.replace(/(^|[\s(（：>。，、；！？])(https?:\/\/[^\s<>\u0000"。，、；！？）]+)/gi, (_, gap, raw) => {
    let target = raw.replace(/[.,;!?]+$/, "");
    const extra = (target.match(/\)/g) || []).length - (target.match(/\(/g) || []).length;
    if (extra > 0) target = target.replace(/\)+$/, tail => tail.slice(extra));
    const link = anchor(target, esc(target));
    return link ? gap + save(link) + raw.slice(target.length) : _;
  });
  return restore(style(s));
}
const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l);
const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
const LIST = /^\s*([-*+]|\d+[.)])\s+/;
const HARD_LINE_BREAK = /(?:^|[^\\])(?:\\\\)*\\$/;
function md(src, dir = null, images = null) {
  const format = s => inline(s, dir, images);
  const L = String(src).replace(/\r/g, "").split("\n"), out = [];
  let i = 0;
  const fence = /^\s*(`{3,}|~{3,})\s*([\w+.#-]*)/;
  const blockStart = (l, n) => fence.test(l) || /^#{1,6}\s/.test(l) || LIST.test(l) || /^\s*>/.test(l) || (l.includes("|") && n !== undefined && isTableSep(n));
  while (i < L.length) {
    const l = L[i]; let m;
    if ((m = l.match(fence))) {
      const end = new RegExp("^\\s*" + m[1][0] + "{" + m[1].length + ",}\\s*$");
      const buf = []; i++;
      while (i < L.length && !end.test(L[i])) buf.push(L[i++]);
      i++;
      const diagram = m[2].toLowerCase() === "mermaid";
      const tools = diagram ? `<button type="button" data-diagram-source>Source</button><button type="button" data-diagram-expand disabled>Expand</button>` : "";
      const tag = diagram ? "markdown-diagram" : "div";
      out.push(`<${tag} class="code${diagram ? " md-mermaid" : ""}"><div class="code-h"><span>${esc(m[2] || "code")}</span>${tools}<button type="button" data-copy>Copy</button></div>${diagram ? '<div class="diagram-stage">Rendering diagram…</div>' : ""}<pre${diagram ? " hidden" : ""}><code>${esc(buf.join("\n"))}</code></pre></${tag}>`);
    } else if ((m = l.match(/^(#{1,6})\s+(.*)$/))) { const n = Math.min(m[1].length + 1, 4); out.push(`<h${n}>${format(m[2])}</h${n}>`); i++; }
    else if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(l)) { out.push("<hr>"); i++; }
    else if (/^\s*>/.test(l)) { const buf = []; while (i < L.length && /^\s*>/.test(L[i])) buf.push(L[i++].replace(/^\s*>\s?/, "")); out.push(`<blockquote>${md(buf.join("\n"), dir, images)}</blockquote>`); }
    else if (l.includes("|") && i + 1 < L.length && isTableSep(L[i + 1])) {
      const head = cells(l); i += 2; const rows = [];
      while (i < L.length && L[i].includes("|") && L[i].trim()) rows.push(cells(L[i++]));
      out.push(`<table><thead><tr>${head.map((c) => `<th>${format(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${format(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
    } else if (LIST.test(l)) {
      const ordered = /^\s*\d/.test(l), items = [];
      while (i < L.length && !fence.test(L[i]) && (LIST.test(L[i]) || (/^\s{2,}\S/.test(L[i]) && items.length))) {
        if (LIST.test(L[i])) items.push([L[i].replace(LIST, "")]);
        else {
          const lines = items.at(-1), previous = lines.length - 1;
          if (HARD_LINE_BREAK.test(lines[previous])) {
            lines[previous] = lines[previous].slice(0, -1);
            lines.push(L[i].trim());
          } else lines[previous] += " " + L[i].trim();
        }
        i++;
      }
      const t = ordered ? "ol" : "ul", start = ordered ? parseInt(l, 10) : 1;
      out.push(`<${t}${start !== 1 ? ` start="${start}"` : ""}>${items.map((lines) => `<li>${lines.map(format).join("<br>")}</li>`).join("")}</${t}>`);
    } else if (!l.trim()) i++;
    else {
      const buf = [];
      while (i < L.length && L[i].trim() && !blockStart(L[i], L[i + 1])) buf.push(L[i++]);
      if (!buf.length) buf.push(L[i++]);
      const lines = buf.map((line, j) => format(j + 1 < buf.length && HARD_LINE_BREAK.test(line) ? line.slice(0, -1) : line));
      out.push(`<p>${lines.join("<br>")}</p>`);
    }
  }
  return out.join("");
}

/* ---------- auth ---------- */
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); setTimeout(() => $("#token").focus(), 50); }
$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  try { await post("/api/login", { token: $("#token").value }); $("#login").classList.add("hidden"); start(); }
  catch { $("#login-err").textContent = "That token didn't work."; }
};

/* ---------- data ---------- */
const ASYNC_PAGES = ["files", "memory", "artifacts", "handoffs", "history", "setup", "t", "discuss", "usage"];  // pages that update themselves
async function refresh() {
  loadTranslationSettings();
  const [nodes, sessions, tasks, projects, handoffs, stats, mem] = await Promise.all([
    api("/api/nodes"), api("/api/sessions"), api("/api/tasks"), api("/api/projects"), api("/api/handoffs"), api("/api/stats"),
    api("/api/fs?path=memory").catch(() => ({ items: [] }))]);
  state.calls = await api("/api/calls").catch(() => null);
  for (const s of sessions) {
    if (s.kind === "gui" && typeof s.conversation_id === "string" && s.conversation_id.trim()) {
      desktopBindings.set(sessionTabKey(s), s.conversation_id);
    }
  }
  state.nodes = nodes.sort((a, b) => a.name.localeCompare(b.name));
  for (const row of $$("dialog[open] .tp-row, .tp-member[open] .tp-row, dialog[open] .ac-defaults")) {
    modelMenus.get(row)?.();
  }
  state.desktopApps = state.nodes.some((n) => (n.gui || []).length);  // the hub hides them when desktop_apps is off
  state.sessions = sessions; state.tasks = tasks; state.projects = projects; state.handoffs = handoffs; state.stats = stats;
  if (typeof pruneTaskDrafts === "function") pruneTaskDrafts(tasks);
  state.taskTimeline?.history.setConnections(state.nodes);
  if (state.cur?.kind === "gui") {
    const current = sessions.find((s) => sameS(s, state.cur));
    if (current) {
      if (state.cur.native_chat && (!current.native_chat || current.conversation_id !== state.cur.conversation_id))
        invalidateNativeChat();
      state.cur.desktop_tui = current.desktop_tui === true;
      state.cur.desktop_terminal = current.desktop_terminal === true;
      state.cur.chatgpt_view = current.chatgpt_view === true;
      state.cur.desktop_image_upload = current.desktop_image_upload === true;
      syncSessionTabs(state.cur);
    }
  }
  state.memory = mem.items.filter((x) => !x.dir);
  for (const s of sessions) if (s.state) state.states[s.node + "|" + s.id] = s.state;
  if (state.project && state.project !== GENERAL && !projects.some((p) => p.slug === state.project)) { state.project = ""; LS.set("aihub.project", ""); }
  renderChrome();
  if (state.cur && state.route.startsWith("s/")) {
    if ((!state.taskTimeline || !sessionTask()) && taskChatChanged()) returnToTask(state.sessionTaskId);
    else renderMeta(state.read);
  }
  const ae = document.activeElement;
  const editing = ae && /INPUT|TEXTAREA|SELECT/.test(ae.tagName) && (ae.closest("#panel") || ae.closest("#view"));
  if (!editing && !$$("dialog[open]").length) {
    const r = state.route.split("/")[0];
    if (r !== "s" && !ASYNC_PAGES.includes(r)) renderView(true);
    if (state.panel === "task" && !state.editingDesc) renderTaskPanel();
    if (state.panel === "overview" && state.taskId) openOverview(state.taskId);  // live: status, agents, progress
  }
  if (taskGroupCurrent(state.taskId) && $("#t-quick").open) loadTaskGroup(state.taskId);
  if (state.cur && sessionTask()) loadTaskGroup(state.sessionTaskId);
}
/* Live pages (design rule): what is on screen follows the hub without a manual reload. Every change on the hub
 * bumps a revision (Hub.changed); we wait for it on /api/changes and redraw the current page shortly after.
 * Pages with their own data loading register a redraw here; others are redrawn by refresh(). A redraw never runs
 * while the user types or has a dialog open (refresh() and liveBusy() check that). */
const LIVE_PAGES = {
  discuss: () => state.roundtable?.refresh(),
  setup: () => { const page = $("#setup-page"); if (page) loadMachineSetup(page); },
  handoffs: () => renderView(true), files: () => renderView(true), memory: () => renderView(true), artifacts: () => renderView(true),
  t: () => { if (typeof renderTaskHeader === "function" && $("#tp")) { renderTaskHeader(); requestTaskPoll(); } },
};
let liveRev = -1, liveTimer = 0, liveRedrawing = false, liveOwed = false;
const liveBusy = () => $$("dialog[open]").length > 0 || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")
  || Boolean($("details.more-menu[open]"));
function liveRefresh() {
  clearTimeout(liveTimer);
  liveTimer = setTimeout(async () => {
    await refresh().catch(() => {});
    liveRedraw();
  }, 300);
}
function liveRedraw() {
  const redraw = LIVE_PAGES[state.route.split("/")[0]];
  if (!redraw) return;
  if (liveBusy() || document.hidden) { liveOwed = true; return; }  // done when the dialog/menu closes (below)
  liveOwed = false;
  liveRedrawing = true;
  try { redraw(); } finally { liveRedrawing = false; }
}
setInterval(() => { if (liveOwed && !liveBusy() && !document.hidden) { refresh().catch(() => {}); liveRedraw(); } }, 700);
// A long-lived tab keeps executing its original scripts across deployments.
// Offer a reload without interrupting a draft, a transfer or a terminal.
function showUiUpdate() {
  const note = document.createElement("div");
  note.className = "toast";
  note.setAttribute("role","status");
  note.innerHTML = `<span>AIHub updated. Save drafts before reloading.</span>
    <button class="btn ghost xs" type="button" data-ui-reload>Reload</button>
    <button class="btn ghost xs" type="button" data-ui-later>Later</button>`;
  $("[data-ui-reload]",note).onclick = () => location.reload();
  $("[data-ui-later]",note).onclick = () => note.remove();
  $("#toasts").append(note);
  return note;
}
async function watchChanges() {
  let uiRevision, update;
  for (;;) {
    try {
      const { rev, ui_revision } = await api(`/api/changes?since=${liveRev}`);
      if (ui_revision && ui_revision !== uiRevision) {
        if (uiRevision) {
          update?.remove();
          update = showUiUpdate();
        }
        uiRevision = ui_revision;
      }
      if (liveRev >= 0 && rev !== liveRev) liveRefresh();
      liveRev = rev;
    } catch { await new Promise((resolve) => setTimeout(resolve, 5000)); }
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) liveRefresh(); });  // catch up after a hidden tab
const GENERAL = "-";
const projTasks = () => state.tasks.filter((t) => !state.project || (state.project === GENERAL ? !t.project : t.project === state.project));
const PCOLORS = ["#2563eb", "#16a34a", "#ea8a1a", "#9333ea", "#db2777", "#0891b2", "#ca8a04", "#dc2626", "#4f46e5", "#059669"];
function projColor(slug) { if (!slug) return "#9ca3af"; let h = 0; for (const c of slug) h = (h * 31 + c.charCodeAt(0)) >>> 0; return PCOLORS[h % PCOLORS.length]; }
const projTitle = (slug) => slug ? (state.projects.find((p) => p.slug === slug)?.title || slug) : "General";
const pdot = (slug) => `<span class="pdot" style="--pc:${projColor(slug)}"></span>`;
const pchip = (slug) => `<span class="pchip">${pdot(slug)}${esc(projTitle(slug))}</span>`;
function groups(tasks) {  // [{slug, title, tasks}] in project order, General last
  const gs = state.projects.map((p) => ({ slug: p.slug, title: p.title, tasks: tasks.filter((t) => t.project === p.slug) }));
  const gen = tasks.filter((t) => !t.project);
  if (gen.length) gs.push({ slug: "", title: "General", tasks: gen });
  return gs;
}
const collapsed = new Set(JSON.parse(LS.get("aihub.collapsed", "[]") || "[]"));

/* ---------- chrome: nav, project picker, bell, search ---------- */
// Keep only IDs in local storage. The task list remains the source of titles, status and membership.
const recentTaskIds = (() => {
  try {
    const ids = JSON.parse(LS.get("aihub.recentTasks", "[]"));
    return Array.isArray(ids) ? ids.filter(id => typeof id === "string").slice(0, 12) : [];
  } catch { return []; }
})();
function rememberTask(id) {
  if (recentTaskIds[0] === id || !state.tasks.some(t => t.id === id)) return;
  const index = recentTaskIds.indexOf(id);
  if (index >= 0) recentTaskIds.splice(index, 1);
  recentTaskIds.unshift(id);
  recentTaskIds.splice(12);
  LS.set("aihub.recentTasks", JSON.stringify(recentTaskIds));
}
function quickTasks() {
  const remaining = new Map(state.tasks.map(t => [t.id, t]));
  const recent = [];
  for (const id of recentTaskIds) {
    if (remaining.has(id)) recent.push(remaining.get(id));
    remaining.delete(id);
  }
  const rest = [...remaining.values()];
  return [...recent, ...rest.filter(t => t.status !== "done"), ...rest.filter(t => t.status === "done")];
}
function renderTaskShortcuts(route) {
  const side = $("#nav-tasks"), strip = $("#tp-switch");
  const show = (route === "t" || route === "tasks") && state.tasks.length > 0;
  side.classList.toggle("hidden", !show);
  if (!show) return;
  const current = route === "t" ? state.route.slice(2) : "";
  const link = t => {
    const label = esc([t.id, t.title, projTitle(t.project), stLabel(t.status)].join(" · "));
    return `<a href="${taskPageHash(t.id)}" title="${label}" aria-label="${label}"${current === t.id ? ' aria-current="page"' : ""}>
      <span class="task-dot ${esc(t.status)}"></span><span class="shortcut-title">${esc(t.title)}</span><small>${esc(t.id)}</small></a>`;
  };
  const tasks = quickTasks();
  for (const box of [side, strip]) {
    if (!box) continue;
    const list = box === side ? tasks : tasks.filter(t => t.id !== current);
    const html = list.slice(0, box === side ? 5 : 8).map(link).join("");
    if (box._links !== html) { box.innerHTML = html; box._links = html; }
  }
}
function renderChrome() {
  const r = state.route.split("/")[0];
  $$("#nav a[data-r]").forEach((a) => a.classList.toggle("on", a.dataset.r === (r === "t" ? "tasks" : r)));
  renderTaskShortcuts(r);
  $("#n-discuss").textContent = state.tasks.filter(t => t.discussion_active).length || "";
  $("#n-memory").textContent = state.stats.find(f => f.name === "memory")?.pending || "";
  $("#n-tasks").textContent = projTasks().filter((t) => t.status !== "done").length || "";
  const ag = agentsRunning();
  $("#n-agents").textContent = ag.length || "";
  $("#nav-running").innerHTML = ag.slice().sort((a, b) => (b.activity || 0) - (a.activity || 0)).slice(0, 8).map((s) => {
    const m = runningIdentity(s), ids = runningTasks(s);
    const scope = m.task || (ids.length > 1 ? ids.length + " tasks" : ids[0]) || s.node;
    const detail = [scope, m.handle && memberTerminal(m)].filter(Boolean).join(" · ");
    const title = [memberDisplay(m), runningTaskLabel(s), s.node, s.name].filter(Boolean).join(" · ");
    return `<a href="${sessHash(s.node, s.id)}" title="${esc(title)}" class="${sameS(state.cur, s) && r === "s" ? "on" : ""}">${avatar(s, "xs")}
      <span class="nm"><span class="running-primary">${memberMarkup(m)}</span><small>${esc(detail)}</small></span>
      <span class="sd ${sessState(s)}"></span></a>`;
  }).join("")
    || `<div class="empty">No open sessions</div>`;
  const onTasks = r === "tasks";
  const gen = state.tasks.filter((t) => !t.project);
  $("#nav-projects").innerHTML = state.projects.map((p) =>
    `<a href="#tasks" data-setproj="${esc(p.slug)}" class="${onTasks && state.project === p.slug ? "on" : ""}">${pdot(p.slug)}<span class="nm">${esc(p.title)}</span><span class="cnt">${p.open || ""}</span></a>`).join("") +
    (gen.length ? `<a href="#tasks" data-setproj="${GENERAL}" class="${onTasks && state.project === GENERAL ? "on" : ""}">${pdot("")}<span class="nm">General</span><span class="cnt">${gen.filter((t) => t.status !== "done").length || ""}</span></a>` : "") +
    (state.projects.length ? "" : `<a href="#projects"><span class="nm muted">+ Create a project</span></a>`);
  $("#proj-name").textContent = state.project ? projTitle(state.project === GENERAL ? "" : state.project) : "All projects";
  const att = ag.filter((s) => sessState(s) === "attention");
  $("#bell-n").textContent = att.length; $("#bell-n").classList.toggle("hidden", !att.length);
}
$("#nav-projects").addEventListener("click", (e) => {
  const a = e.target.closest("[data-setproj]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (location.hash === "#tasks") return setProject(a.dataset.setproj);
  state.project = a.dataset.setproj;
  LS.set("aihub.project", state.project);
  location.hash = "tasks";
});
function setProject(slug) { state.project = slug; LS.set("aihub.project", slug); renderChrome(); renderView(); }
function closeMenus(except) {
  for (const m of ["#proj-menu", "#bell-menu", "#q-res"]) if (m !== except) $(m).classList.add("hidden");
  if (except !== "#q-res") {
    $("#q").setAttribute("aria-expanded", "false");
    $("#q").removeAttribute("aria-activedescendant");
  }
}
document.addEventListener("click", (e) => { if (!e.target.closest(".proj, .bellw, .gsearch")) closeMenus(); });
$("#proj-btn").onclick = () => {
  const m = $("#proj-menu"); const wasOpen = !m.classList.contains("hidden"); closeMenus();
  if (wasOpen) return;
  m.innerHTML = `<div class="mi" data-p="">${ic("layers")}<div class="txt"><div>All projects</div><small>${state.tasks.length} tasks</small></div></div>` +
    state.projects.map((p) => `<div class="mi" data-p="${esc(p.slug)}">${pdot(p.slug)}<div class="txt"><div>${esc(p.title)}</div><small>${p.open} open · ${p.tasks} tasks</small></div></div>`).join("") +
    `<div class="mi" data-p="${GENERAL}">${pdot("")}<div class="txt"><div>General</div><small>Tasks without a project</small></div></div>` +
    `<div class="mi" data-new>${ic("plus")}<div class="txt"><div>New project…</div></div></div>`;
  m.classList.remove("hidden");
};
$("#proj-menu").onclick = (e) => { const it = e.target.closest(".mi"); if (!it) return; closeMenus(); if (it.dataset.new !== undefined) openProjectDlg(); else setProject(it.dataset.p); };
$("#bell").onclick = () => {
  const m = $("#bell-menu"); const wasOpen = !m.classList.contains("hidden"); closeMenus();
  if (wasOpen) return;
  const ag = agentsRunning(), att = ag.filter((s) => sessState(s) === "attention"), busy = ag.filter((s) => sessState(s) === "busy");
  const row = (s) => `<div class="mi" data-go="${sessHash(s.node, s.id)}">${avatar(s, "sm")}<div class="txt"><div>${esc(runningName(s))} · ${esc(s.node)}</div><small>${esc(runningTaskLabel(s) || s.cwd || "Desktop app")}</small></div><span class="pill ${sessState(s)}">${STATE_LABEL[sessState(s)]}</span></div>`;
  m.innerHTML = (att.length ? `<div class="mh">Waiting for you</div>${att.map(row).join("")}` : `<div class="none">No agent is waiting for input.</div>`) +
    (busy.length ? `<div class="mh">Working</div>${busy.map(row).join("")}` : "");
  m.classList.remove("hidden");
};
$("#bell-menu").onclick = (e) => { const it = e.target.closest("[data-go]"); if (it) { closeMenus(); location.hash = it.dataset.go; } };

// global search
function searchResults(q) {
  q = q.toLowerCase(); const hit = (...xs) => xs.some((x) => String(x || "").toLowerCase().includes(q));
  const res = [];
  for (const t of quickTasks()) {
    if (!q && state.route === "t/" + t.id) continue;
    if (q && !hit(t.title, t.id, t.project, projTitle(t.project), (t.tags || []).join(" "), t.description)) continue;
    const label = [t.id, projTitle(t.project), stLabel(t.status)].join(" · ");
    res.push({ g: q ? "Tasks" : "Switch task", html: `${ic("tasks")}<div class="txt"><div>${esc(t.title)}</div><small>${esc(label)}</small></div>`,
      go: () => { location.hash = taskPageHash(t.id); } });
  }
  if (!q) return res;
  for (const p of state.projects.filter((p) => hit(p.title, p.slug, p.description)).slice(0, 4))
    res.push({ g: "Projects", html: `${ic("folder")}<div class="txt"><div>${esc(p.title)}</div><small>${esc(p.rel)}</small></div>`, go: () => { setProject(p.slug); location.hash = "tasks"; } });
  for (const s of agentsRunning().filter((s) => hit(s.agent, runningName(s), runningTaskLabel(s), s.cwd, s.node, s.name)).slice(0, 5))
    res.push({ g: "Agents", html: `${avatar(s, "sm")}<div class="txt"><div>${esc(runningName(s))} · ${esc(s.node)}</div><small>${esc(runningTaskLabel(s) || s.cwd || "Desktop app")}</small></div>`, go: () => (location.hash = sessHash(s.node, s.id)) });
  for (const m of state.memory.filter((m) => hit(m.name)).slice(0, 4))
    res.push({ g: "Memory", html: `${ic("brain")}<div class="txt"><div>${esc(m.name)}</div><small>memory/</small></div>`, go: () => previewFile("memory/" + m.name) });
  for (const h of state.handoffs.filter((h) => hit(h.from, h.to, h.note, h.title, h.task)).slice(0, 4))
    res.push({ g: "Handoffs", html: `${ic("handoff")}<div class="txt"><div>${esc(agentInfo(h.from).label)} → ${esc(agentInfo(h.to).label)}</div><small>${esc(h.note || h.title || h.rel)}</small></div>`, go: () => previewFile(h.rel) });
  return res;
}
let qSel = 0, qRes = [];
function renderSearch() {
  const q = $("#q").value.trim(), m = $("#q-res");
  qRes = searchResults(q);
  if (!q && !qRes.length) { closeMenus(); return; }
  qSel = Math.min(qSel, Math.max(qRes.length - 1, 0));
  let g = "";
  m.innerHTML = qRes.map((r, i) => (r.g !== g ? `<div class="mh" role="presentation">${(g = r.g)}</div>` : "") +
    `<div class="mi ${i === qSel ? "sel" : ""}" id="q-item-${i}" role="option" aria-selected="${i === qSel}" data-i="${i}">${r.html}</div>`).join("")
    || `<div class="none">No results for “${esc(q)}”</div>`;
  closeMenus("#q-res"); m.classList.remove("hidden");
  $("#q").setAttribute("aria-expanded", "true");
  if (qRes.length) $("#q").setAttribute("aria-activedescendant", "q-item-" + qSel);
  else $("#q").removeAttribute("aria-activedescendant");
  if (qSel === 0) m.scrollTop = 0;
  else $(".sel", m)?.scrollIntoView({block:"nearest"});
}
function chooseResult(index) {
  const result = qRes[index];
  if (!result || $("#q-res").classList.contains("hidden")) return;
  $("#q").value = ""; $("#q").blur(); closeMenus();
  result.go();
}
$("#q").oninput = $("#q").onfocus = () => { qSel = 0; renderSearch(); };
$("#q").onclick = () => { if ($("#q-res").classList.contains("hidden")) renderSearch(); };
$("#q").onkeydown = (e) => {
  if (e.isComposing) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); qSel = (qSel + (e.key === "ArrowDown" ? 1 : -1) + qRes.length) % Math.max(qRes.length, 1); renderSearch(); }
  else if (e.key === "Enter") { e.preventDefault(); chooseResult(qSel); }
  else if (e.key === "Escape" || e.key === "Tab") { if (e.key === "Escape") $("#q").blur(); closeMenus(); }
};
$("#q-res").onclick = (e) => { const it = e.target.closest(".mi[data-i]"); if (it) chooseResult(+it.dataset.i); };
$("#kbd").textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ K" : "Ctrl K";
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "k" || e.isComposing || $("dialog[open]")) return;
  e.preventDefault();
  const q = $("#q");
  q.value = "";
  if (document.activeElement === q) q.onfocus();
  else q.focus();
});
$("#menu").onclick = () => $("#app").classList.toggle("nav-open");
$("#scrim").onclick = () => $("#app").classList.remove("nav-open");
$("#nav").addEventListener("click", (e) => { if (e.target.closest("a")) $("#app").classList.remove("nav-open"); });

/* ---------- router ---------- */
async function route() {
  const hash = location.hash;
  if (hash.startsWith("#preview?")) {
    history.replaceState(history.state, "", "#files");
    await route();
    if (location.hash === "#files") await openPreviewHash(hash);
    return;
  }
  if (!hash.startsWith("#t/")) leaveTaskPage();
  state.roundtable?.dispose();
  state.usage?.dispose();
  state.usage = null;
  state.roundtable = null;
  state.btw?.dispose();
  state.btw = null;
  state.taskTimeline?.flow?.dispose();
  if (state.sessionTaskId) delete taskGroupRecord(state.sessionTaskId).flowData;
  state.taskTimeline?.history.dispose();
  state.taskTimeline = null;
  if (attachmentDialog.open && attachmentView?.scope.hash !== hash) attachmentDialog.close();
  const [path, query = ""] = hash.slice(1).split("?", 2);
  const taskRoute = path === "tasks" || path.startsWith("s/");
  const params = new URLSearchParams(query);
  const task = taskRoute ? params.get("task") || "" : "";
  const participant = path.startsWith("s/") ? params.get("participant") || "" : "";
  const nextRoute = decodeURIComponent(taskRoute ? path : hash.slice(1));
  if (chatgptLaunchHash !== location.hash) chatgptLaunchHash = null;
  if (nextRoute.startsWith("t/")) {
    rememberTask(nextRoute.slice(2));
    if (state.panel) closePanel();
  }
  closeMenus();
  state.route = nextRoute;
  if (desktopTuiView && state.route !== `s/${desktopTuiView.session.node}/${desktopTuiView.session.id}`) clearDesktopTui();
  clearTimeout(state.poll);
  const isS = state.route.startsWith("s/");
  const priorTask = state.sessionTaskId, priorMember = state.sessionTaskMemberId;
  state.sessionTaskId = isS ? task : "";
  state.sessionTaskMemberId = "";
  state.sessionTaskExplicitMember = Boolean(isS && task && participant);
  $("#view").classList.toggle("hidden", isS);
  $("#session").classList.toggle("hidden", !isS);
  if (isS) {
    let [, node, ...rest] = state.route.split("/"); let id = rest.join("/");
    let scopedSession;
    if (participant && !task) { location.hash = "tasks"; return; }
    if (task) {
      state.cur = null;
      if (!state.tasks.some(item => item.id === task)) return returnToTask(task);
      if (desktopTuiView) clearDesktopTui();
      $("#session").classList.add("hidden");
      $("#view").classList.remove("hidden");
      $("#view").textContent = "Opening task chat…";
      // A pending panel refresh may have started before the restart. Resolve the link from a fresh roster.
      const group = taskGroupRecord(task);
      if (group.loading) await group.loading;
      if (location.hash !== hash) return;
      await loadTaskGroup(task);
      if (location.hash !== hash) return;
      if (group.error) return returnToTask(task, group.error);
      const selected = resolveTaskMember(group.participants, node, id, participant);
      // Legacy URLs without a participant refer only to the assigned chat.
      const record = state.tasks.find(item => item.id === task);
      if (!record || (!selected && (participant || group.participants.length || !sessionTask({node, id})))) return returnToTask(task);
      if (!participant && selected && !taskMemberContinues(selected, record.assignee_node, record.assignee_session)) {
        return returnToTask(task);
      }
      // The task page can read saved messages, but a stale terminal bookmark must never open a reused pane.
      if (taskMemberHistoryOnly(selected)) return location.replace(taskPageHash(task));
      if (selected) {
        selectSessionMember(task, selected);
        node = selected.node;
        id = selected.session;
        scopedSession = taskMemberSession(selected);
      }
      $("#view").classList.add("hidden");
      $("#session").classList.remove("hidden");
    }
    let s = scopedSession || state.sessions.find((x) => x.node === node && x.id === id);
    if (!s) {
      state.cur = null;
      await refresh().catch(() => {});
      if (location.hash !== hash) return;
      s = state.sessions.find((x) => x.node === node && x.id === id);
    }
    if (!s && (sessionTask({node, id}) || chatgptLaunchHash || savedSessionTab({node, id}) || desktopBindings.has(sessionTabKey({node, id})))) {
      state.cur = null;
      $("#session").classList.add("hidden");
      $("#view").classList.remove("hidden");
      $("#view").textContent = "Waiting for this session to reconnect…";
      state.poll = setTimeout(route, 1800);
      return;
    }
    if (!s) { toast("That session is no longer running.", true); location.hash = "agents"; return; }
    // Bare tmux links always lead to the live terminal. Task links still
    // open their conversation unless they explicitly request a screen.
    const tab = params.get("tab");
    const initialTab = !hasTerminal(s) ? "" : !task ? (tab === "chat" ? "chat" : "screen")
      : tab === "screen" ? "screen" : "";
    closePanel(); openSession(s, priorTask !== state.sessionTaskId || priorMember !== state.sessionTaskMemberId, initialTab);
  } else {
    if (["settings", "setup", "discuss", "usage"].includes(nextRoute.split("/")[0]) && state.panel) closePanel();
    state.cur = null; renderView(); $("#view").scrollTop = 0;
    if (task && state.tasks.some((t) => t.id === task)) openTask(task);
  }
  renderChrome();
}
window.addEventListener("hashchange", route);
const PAGES = () => ({ "": pageDashboard, projects: pageProjects, tasks: pageTasks, agents: pageAgents, history: pageHistory, memory: pageMemory,
  handoffs: pageHandoffs, artifacts: pageArtifacts, files: pageFiles, settings: pageSettings, setup: pageSetup, t: pageTask, discuss: () => pageDiscuss(),
  usage: () => pageUsage(), network: pageNetwork });
function renderView(keepScroll) {
  const r = state.route.split("/")[0];
  if (r === "s") return;
  const v = $("#view"), top = v.scrollTop;
  const out = (PAGES()[r] || pageDashboard)();
  if (typeof out === "string") {
    const translationCard = r === "settings" && $("#translation-settings", v);
    v.innerHTML = out;
    if (translationCard) $("#translation-settings", v).replaceWith(translationCard);
    hydrateIcons(v); bindView(); if (keepScroll) v.scrollTop = top;
  }
}

/* ---------- task board ---------- */
narrowTasks.addEventListener("change", () => {
  state.mode = preferredTaskMode();
  if (state.route === "" || state.route === "tasks") renderView(true);
});
const isHumanPause = (t) => t.phase === "waiting_user" || t.phase === "continuation_uncertain";
const acceptanceSourceLabel = (t) => t.acceptance_source === "self" ? "Self-checked"
  : t.acceptance_source === "independent" ? "Independently verified" : "";
function taskBadge(t) {
  const acc = t.acceptance || [], allPass = acc.length && acc.every((a) => a.state === "pass");
  if (t.phase === "submitting") return `<span class="badge2 run">Submitting</span>`;
  if (t.phase === "running") return `<span class="badge2 run">Running</span>`;
  if (t.phase === "verifying") return `<span class="badge2 run">Verifying</span>`;
  if (t.phase === "waiting_user") return `<span class="badge2 warn">${ic("user")}Waiting for you</span>`;
  if (t.phase === "continuation_uncertain") return `<span class="badge2 warn">${ic("alert")}${t.human_action?.source === "submission" ? "Submission unconfirmed" : "Continuation unconfirmed"}</span>`;
  if (t.result === "blocked" && t.status !== "done") return `<span class="badge2 bad" title="${esc(t.result_note)}">${ic("alert")}Blocked</span>`;
  if (acc.some((a) => a.state === "fail") && t.status !== "done") return `<span class="badge2 bad" title="${esc(t.result_note)}">${ic("x")}Not met</span>`;
  if (t.result === "failed" && t.status !== "done") return `<span class="badge2 bad" title="${esc(t.result_note)}">${ic("x")}Failed</span>`;
  if (t.status === "done") {
    const source = acceptanceSourceLabel(t);
    if (allPass && (t.verified || source))
      return `<span class="badge2 ok" title="${esc([source, t.verified].filter(Boolean).join(" · "))}">${ic("check")}${t.acceptance_source === "self" ? source : "Verified"}</span>`;
    return `<span class="badge2 warn" title="Marked done without passing verification">Unverified</span>`;
  }
  return "";
}
function taskChatLink(t) {
  return `<a class="task-open-chat icon-btn sm" draggable="false" href="${taskPageHash(t.id)}"
    aria-label="Open chat for ${esc(t.title)}" title="Open task chat · ${esc(t.id)}">${ic("chat")}</a>`;
}
function taskCard(t, showProj) {
  const done = t.checklist.filter((c) => c.done).length, n = t.checklist.length;
  const acceptanceHint = ["Acceptance criteria passed", acceptanceSourceLabel(t)].filter(Boolean).join(" · ");
  return `<div class="tcard ${state.taskId === t.id ? "on" : ""}" draggable="true" data-task="${esc(t.id)}">
    <div class="tt"><button class="chk ${t.status === "done" ? "on" : ""}" data-done="${esc(t.id)}" aria-label="Mark done">${ic("check")}</button><span>${esc(t.title)}</span>${taskChatLink(t)}</div>
    ${t.tags.length ? `<div class="tags">${t.tags.map((g) => `<span class="tag">${esc(g)}</span>`).join("")}</div>` : ""}
    ${showProj ? `<div>${pchip(t.project)}</div>` : ""}
    <div class="meta">${t.assignee ? `<span class="mini">${avatar(t.assignee, "xs")}${esc(agentInfo(t.assignee).label)}</span>` : ""}${taskBadge(t)}
      <span class="sp">${(t.acceptance || []).length ? `<span class="mini" title="${esc(acceptanceHint)}">${ic("check")}${t.acceptance.filter((a) => a.state === "pass").length}/${t.acceptance.length}</span>` : ""}${n ? `<span class="mini">${ic("tasks")}${done}/${n}</span>` : ""}${t.due ? `<span class="mini">${ic("cal")}${esc(fmtDue(t.due))}</span>` : ""}
      ${t.priority !== "medium" ? `<span class="mini prio-${t.priority}" title="${t.priority} priority">${ic("flag")}</span>` : ""}</span></div></div>`;
}
function boardHTML(tasks, showProj, proj) {
  return `<div class="board">${STATUS.map(([k, label]) => {
    const ts = tasks.filter((t) => t.status === k).sort((a, b) => (PRANK[a.priority] - PRANK[b.priority]) || String(b.updated).localeCompare(String(a.updated)));
    return `<div class="col ${k}" data-col="${k}"><div class="col-h"><b>${label}</b><span class="cnt">${ts.length}</span><button class="icon-btn sm" data-add="${k}" ${proj !== undefined ? `data-addp="${esc(proj)}"` : ""} title="Add task">${ic("plus")}</button></div>
      ${ts.map((t) => taskCard(t, showProj)).join("")}${ts.length ? "" : `<button class="addcard" data-add="${k}" ${proj !== undefined ? `data-addp="${esc(proj)}"` : ""}>+ Add a task</button>`}</div>`;
  }).join("")}</div>`;
}
function taskNeedsAttention(t) {
  return t.status !== "done" && (isHumanPause(t) || t.status === "review" ||
    ["blocked", "failed"].includes(t.result) || t.acceptance?.some(a => a.state === "fail"));
}
function taskFocusOrder(a,b) {
  const rank = t => taskNeedsAttention(t) ? 0 : t.status === "done" ? 3 : t.status === "in_progress" || t.phase ? 1 : 2;
  return rank(a) - rank(b) || String(b.updated).localeCompare(String(a.updated)) || PRANK[a.priority] - PRANK[b.priority];
}
function compactTasks(tasks, showProj) {
  return `<div class="compact-tasks">${tasks.slice().sort(taskFocusOrder).map(t =>
    `<div class="tcard" data-task="${esc(t.id)}">
       <div class="tt"><span>${esc(t.title)}</span>${taskChatLink(t)}</div>
       <div class="meta"><span class="st ${t.status}">${stLabel(t.status)}</span>${taskBadge(t)}
       <span>${esc(t.id)}</span>${showProj ? pchip(t.project) : ""}</div>
     </div>`).join("")}</div>`;
}
function listHTML(tasks, showProj) {
  if (!tasks.length) return `<div class="card-b"><div class="blank">No tasks yet.</div></div>`;
  if (narrowTasks.matches) return compactTasks(tasks, showProj);
  const order = (t) => STATUS.findIndex((s) => s[0] === t.status);
  return `<div class="card-b" style="overflow-x:auto"><table class="tlist"><thead><tr><th>Task</th><th>Status</th><th>Assignee</th><th>Priority</th><th>Due</th><th>Progress</th></tr></thead><tbody>${
    tasks.slice().sort((a, b) => order(a) - order(b) || PRANK[a.priority] - PRANK[b.priority]).map((t) => {
      const done = t.checklist.filter((c) => c.done).length, n = t.checklist.length;
      return `<tr data-task="${esc(t.id)}"><td>${taskChatLink(t)}<b>${esc(t.title)}</b> <span class="muted small">${esc(t.id)}</span>${showProj ? `<div>${pchip(t.project)}</div>` : ""}</td><td><span class="st ${t.status}">${stLabel(t.status)}</span> ${taskBadge(t)}</td>
        <td>${t.assignee ? `<span class="mini">${avatar(t.assignee, "xs")} ${esc(agentInfo(t.assignee).label)}</span>` : `<span class="muted">—</span>`}</td>
        <td><span class="mini prio-${t.priority}">${ic("flag")} ${t.priority}</span></td><td>${esc(fmtDue(t.due)) || `<span class="muted">—</span>`}</td>
        <td>${n ? `<div class="prog" style="min-width:110px"><div class="bar"><span style="width:${Math.round(done / n * 100)}%"></span></div><b>${done}/${n}</b></div>` : `<span class="muted">—</span>`}</td></tr>`;
    }).join("")}</tbody></table></div>`;
}
function boardCard(title) {
  const ts = projTasks(), showProj = !state.project;
  return `<div class="card"><div class="card-h">${ic("board")}<h2>${title}</h2><span class="sub">${ts.length} task${ts.length === 1 ? "" : "s"} · Shared across agents</span>
    <span class="go"></span>${modeSeg()}</div>
    ${state.mode === "list" ? listHTML(ts, showProj) : boardHTML(ts, showProj)}</div>`;
}
const modeSeg = () => `<div class="seg">${["Board","List"].map(label => {
  const mode = label.toLowerCase(), selected = state.mode === mode;
  return `<button data-m="${mode}" class="${selected ? "on" : ""}" aria-label="${label}" aria-pressed="${selected}">${ic(mode)}<span>${label}</span></button>`;
}).join("")}</div>`;
function groupedHTML() {
  if (narrowTasks.matches && state.mode === "list") return `<div class="card">${listHTML(projTasks(),true)}</div>`;
  const gs = groups(state.tasks);
  return (gs.map((g) => {
    const n = g.tasks.length, done = g.tasks.filter((t) => t.status === "done").length, open = n - done;
    const key = g.slug || GENERAL, closed = collapsed.has(key);
    return `<div class="card pgroup ${closed ? "closed" : ""}"><div class="pg-h" data-toggle="${esc(key)}">${ic("chev", "chev")}${pdot(g.slug)}<h2>${esc(g.title)}</h2>
      <span class="sub">${open} open · ${n} total</span><span class="grow"></span>
      ${n ? `<div class="bar mbar"><span style="width:${Math.round(done / n * 100)}%"></span></div>` : ""}
      ${g.slug ? `<button class="icon-btn sm" data-setp="${esc(g.slug)}" title="Open only this project">${ic("right")}</button>` : ""}
      <button class="icon-btn sm" data-add="todo" data-addp="${esc(g.slug)}" title="Add task to ${esc(g.title)}">${ic("plus")}</button></div>
      <div class="pg-b">${state.mode === "list" ? listHTML(g.tasks) : boardHTML(g.tasks, false, g.slug)}</div></div>`;
  }).join("") || `<div class="blank">No projects or tasks yet. Create a project, then add tasks to it.</div>`);
}
function bindBoard(root) {
  $$("[data-m]", root).forEach((b) => (b.onclick = () => { state.mode = b.dataset.m; LS.set(taskModeKey(), state.mode); renderView(true); }));
  $$("[data-add]", root).forEach((b) => (b.onclick = (e) => { e.stopPropagation(); openTaskDlg(b.dataset.add, b.dataset.addp); }));
  $$("[data-toggle]", root).forEach((h) => (h.onclick = () => {
    const k = h.dataset.toggle; collapsed.has(k) ? collapsed.delete(k) : collapsed.add(k);
    LS.set("aihub.collapsed", JSON.stringify([...collapsed])); h.closest(".pgroup").classList.toggle("closed");
  }));
  $$("[data-setp]", root).forEach((b) => (b.onclick = (e) => { e.stopPropagation(); setProject(b.dataset.setp); }));
  $$("[data-done]", root).forEach((b) => (b.onclick = (e) => {
    e.stopPropagation(); const t = state.tasks.find((x) => x.id === b.dataset.done);
    patchTask(t.id, { status: t.status === "done" ? "todo" : "done" });
  }));
  $$("[data-task]", root).forEach((c) => {
    c.onclick = (e) => { if (!e.target.closest("[data-done], .task-open-chat")) openOverview(c.dataset.task); };  // overview first
    c.ondblclick = (e) => { if (!e.target.closest("[data-done], .task-open-chat")) location.hash = taskPageHash(c.dataset.task); };
    c.ondragstart = (e) => { e.dataTransfer.setData("text/plain", c.dataset.task); c.classList.add("dragging"); };
    c.ondragend = () => c.classList.remove("dragging");
  });
  $$("[data-col]", root).forEach((col) => {
    col.ondragover = (e) => { e.preventDefault(); col.classList.add("over"); };
    col.ondragleave = () => col.classList.remove("over");
    col.ondrop = (e) => { e.preventDefault(); col.classList.remove("over"); const id = e.dataTransfer.getData("text/plain"); const t = state.tasks.find((x) => x.id === id); if (t && t.status !== col.dataset.col) patchTask(id, { status: col.dataset.col }); };
  });
}

/* ---------- pages ---------- */
function bindView() {
  const v = $("#view");
  const exchanges = $("#recent-exchanges",v);
  if (exchanges) loadAgentExchanges(exchanges);
  if (state.route === "settings") bindTranslationSettings();
  const setup = $("#setup-page", v);
  if (setup) loadMachineSetup(setup);
  const networkPage = $("#network-page", v);
  if (networkPage) loadNetwork(networkPage);
  const handoffs = $("#handoffs-page", v);
  if (handoffs) bindHandoffsPage(handoffs);
  const library = $(".library", v);
  if (library) bindLibrary(library);
  const recent = $("#dashboard-products", v);
  if (recent && state.tracking) loadRecentProducts(recent);
  const workspace = $("#workspace-page", v);
  if (workspace) bindWorkspace(workspace);
  const history = $("#history-page", v);
  if (history) bindHistoryPage(history);
  bindBoard(v);
  $$("[data-go]", v).forEach((el) => (el.onclick = (e) => { e.stopPropagation(); location.hash = el.dataset.go; }));
  $$("[data-preview]", v).forEach((el) => (el.onclick = () => previewFile(el.dataset.preview)));
  $$("[data-start]", v).forEach((el) => (el.onclick = (e) => { e.stopPropagation(); const [n, p, rel] = el.dataset.start.split("|"); openNew(n, p, rel); }));
  $$("[data-proj]", v).forEach((el) => (el.onclick = (e) => { e.stopPropagation(); setProject(el.dataset.proj); location.hash = "tasks"; }));
  $$("[data-proj-chats]", v).forEach((el) => (el.onclick = (e) => { e.stopPropagation(); setProject(el.dataset.projChats); location.hash = "history"; }));
  $$("[data-act]", v).forEach((el) => (el.onclick = (e) => { e.stopPropagation(); ACTIONS[el.dataset.act]?.(el); }));
}
const ACTIONS = {
  connect: () => openConnectWizard(),
  newproject: () => openProjectDlg(), newagent: () => openNew(), newtask: () => openTaskDlg("todo"),
  projectsession: (el) => openProjectSession(el.dataset.project),
  launchchatgpt: (el) => launchChatgpt(el),
  newnote: () => openEditor("memory/", true),
  upload: (el) => { const inp = document.createElement("input"); inp.type = "file"; inp.multiple = true; inp.onchange = () => uploadTo(el.dataset.dir, inp.files); inp.click(); },
};
async function uploadTo(dir, files) {
  if (!files.length) return;
  const route = state.route;
  const fd = new FormData(); for (const f of files) fd.append("file", f, f.name);
  const url = "/api/fs/upload?path=" + encodeURIComponent(dir);
  const upload = (suffix = "") => api(url + suffix, {method:"POST", body:fd});
  try {
    let r;
    try { r = await upload(); }
    catch (error) {
      const {conflicts,stamp} = error.upload || {};
      if (error.status !== 409 || !conflicts?.length || !stamp) throw error;
      if (!confirm(`Replace these files in ${dir}?\n\n${conflicts.join("\n")}\n\nOnly tracked files with version history may keep earlier copies. Cancel skips the entire upload.`)) return;
      r = await upload("&confirm=" + encodeURIComponent(stamp));
    }
    if (r.failed?.length) {
      alert(`Not saved\n${r.failed.join("\n")}\n\nSaved\n${r.saved.join("\n") || "None"}\n\nCheck for file changes, permissions or available space before retrying.`);
      return;
    }
    const replaced = r.replaced?.length || 0;
    toast(replaced ? `Saved ${r.saved.length} · Replaced ${replaced} in place` : `Uploaded ${r.saved.length} file(s)`);
  } catch (e) { toast(e.message, true); }
  finally {
    if (state.route === route) {
      const page = $("#artifacts-page");
      if (page?.reloadArtifacts) page.reloadArtifacts();
      else renderView(true);
    }
  }
}
const secH = (t, first) => `<h3 class="muted small" style="margin:${first ? 0 : 26}px 6px 10px;text-transform:uppercase;letter-spacing:.07em">${t}</h3>`;

function dashboardFocus(tasks, agents) {
  const prompts = agents.filter(s => sessState(s) === "attention");
  const needs = tasks.filter(taskNeedsAttention);
  const active = tasks.filter(t => t.status !== "done" && !taskNeedsAttention(t) && (t.status === "in_progress" || t.phase));
  const count = prompts.length + needs.length;
  if (!count && !active.length) return "";
  const row = (link, label, context, badge) => `<a class="wi" href="${link}">
    <span class="txt"><span class="a"><span dir="auto">${esc(label)}</span></span>
    <span class="b">${esc(context)}</span></span>${badge}${ic("right","arrow")}</a>`;
  const renderTask = t => row(taskPageHash(t.id), t.title, t.id+" · "+projTitle(t.project),
    taskBadge(t) || `<span class="st ${t.status}">${stLabel(t.status)}</span>`);
  const rows = [
    ...prompts.map(s => row(sessHash(s.node,s.id),runningName(s),runningTaskLabel(s) || s.node,
      '<span class="pill attention">Needs input</span>')),
    ...needs.sort(taskFocusOrder).map(renderTask),
    ...active.sort(taskFocusOrder).slice(0,count ? 0 : 4).map(renderTask)
  ];
  return `<section class="card dashboard-focus">
    <div class="card-h">${ic(count ? "alert" : "tasks")}<h2>${count ? "Needs attention" : "In progress"}</h2>
      <span class="sub">${count || active.length}</span>
      <a class="go" href="#tasks">All tasks ${ic("right")}</a></div>
    <div class="card-b wl">${rows.join("")}</div></section>`;
}
function pageDashboard() {
  const tasks = projTasks();
  const open = tasks.filter(t => t.status !== "done").length;
  const project = state.projects.find(p => p.slug === state.project);
  const agents = project ? sessionsForProject(project) : state.project === GENERAL
    ? agentsRunning().filter(s => runningTasks(s).some(id => tasks.some(t => t.id === id))) : agentsRunning();
  const rank = s => sessState(s) === "attention" ? 0 : sessState(s) === "busy" ? 1 : 2;
  const ag = agents.sort((a,b) => rank(a) - rank(b) || (b.activity || 0) - (a.activity || 0));
  const agentsW = ag.slice(0, 4).map((s) => `<a class="wi" href="${sessHash(s.node, s.id)}">${avatar(s, "lg")}<div class="txt">
      <div class="a"><span>${esc(runningName(s))}</span><span class="pill ${sessState(s)}">${STATE_LABEL[sessState(s)]}</span></div>
      <div class="b">${esc(runningTaskLabel(s) || base(runningFolder(s)) || s.node)} · ${s.activity ? "Last active " + ago(s.activity, " ago") : esc(agentInfo(s).sub)}</div></div>${ic("chev", "arrow")}</a>`).join("")
    || `<div class="empty-w">No open agent sessions. <a href="#agents">Start one</a>.</div>`;
  return `<div class="page"><div class="ph"><div><h1>Dashboard</h1><p>${open} open task${open === 1 ? "" : "s"} · ${ag.length} open session${ag.length === 1 ? "" : "s"}</p></div>
    <div class="acts"><a href="#files" class="btn ghost sm">${ic("folder")}Browse files</a></div></div>
    <div class="dash">${dashboardFocus(tasks,ag)}
      <div class="dash-lists">
        <div class="card"><div class="card-h">${ic("bolt")}<h2>Active Agents</h2><a class="icon-btn sm go" href="#agents" aria-label="All agents">${ic("right")}</a></div><div class="card-b wl">${agentsW}</div></div>
        <div class="card"><div class="card-h">${ic("cube")}<h2>Artifacts</h2><a class="icon-btn sm go" href="#artifacts" aria-label="All artifacts">${ic("right")}</a></div>
          <div class="card-b wl" id="dashboard-products"><div class="empty-w"><a href="#artifacts">View artifacts</a></div></div></div>
      </div>${boardCard("Task Board")}</div></div>`;
}

async function loadRecentProducts(el) {
  try {
    const {items} = await api("/api/tracked-artifacts", {cache:"no-store"});
    if (!el.isConnected) return;
    const recent = items.filter(x => !state.project || x.project === state.project || (!x.project && state.project === GENERAL)).slice(0,4);
    el.innerHTML = recent.map(p => {
      const icon = /\.excalidraw$/i.test(p.rel) ? "layers" : isImg(p.rel) ? "image" : "file";
      const version = p.missing ? '<span class="pill attention">Missing</span>'
        : `<span class="tracked-version" title="Tracked revision ${esc(p.revision)}">Rev ${esc(p.revision)}</span>`;
      return `<button type="button" class="wi" title="${esc(p.rel)}">
        <span class="avatar lg" aria-hidden="true">${ic(icon)}</span>
        <span class="txt">
          <span class="a"><span dir="auto" title="${esc(p.title)}">${esc(p.title)}</span></span>
          <span class="b"><span>${esc(p.project ? projTitle(p.project) : "Shared")}</span>${p.missing ? "" : " · " + esc(fmtSize(p.size))}</span>
        </span>${version}${ic("chev", "arrow")}</button>`;
    }).join("") || '<div class="empty-w">Track a file from <a href="#artifacts">Artifacts</a> or ask an agent to track it in chat.</div>';
    $$("button", el).forEach((b,i) => b.onclick = () => {
      if (recent[i].missing) location.hash = "artifacts";
      else previewFile(recent[i].rel);
    });
  } catch {
    el.innerHTML = '<div class="empty-w">Unable to load tracked files. <a href="#artifacts">Open Artifacts</a></div>';
  }
}
function pageTasks() {
  const sel = state.project, p = state.projects.find((x) => x.slug === sel);
  const where = sel === GENERAL ? "<code>tasks/</code>" : p ? `<code>${esc(p.rel)}/tasks/</code>` : "each project's <code>tasks/</code> folder";
  const head = sel ? `<span style="display:inline-flex;align-items:center;gap:12px"><span class="pdot" style="--pc:${projColor(sel === GENERAL ? "" : sel)};width:14px;height:14px;border-radius:5px"></span>${esc(projTitle(sel === GENERAL ? "" : sel))}</span>` : "Tasks";
  const projectSessions = p ? sessionsForProject(p) : [];
  return `<div class="page page-tasks"><div class="ph"><div><h1>${head}</h1><p>One Markdown file per task in ${where} — you and your agents edit the same files.</p></div>
    <div class="acts">${sel ? `<button class="btn ghost sm" data-setp="">${ic("layers")}All projects</button>` : modeSeg()}
    ${p ? `<button class="btn soft sm" data-act="projectsession" data-project="${esc(p.slug)}">${ic("terminal")}New session</button>` : ""}
    <button class="btn primary sm" data-act="newtask">${ic("plus")}New task</button></div></div>
    ${projectSessions.length ? `<div class="project-sessions"><b class="muted small">Sessions</b>${projectSessions.map((s) =>
      `<a class="btn ghost sm" href="${sessHash(s.node, s.id)}">${avatar(s, "xs")}${esc(s.name || s.id)} <span class="muted">${esc(s.node)}</span></a>`).join("")}</div>` : ""}
    ${sel ? boardCard(sel === GENERAL ? "General" : esc(p?.title || sel)) : groupedHTML()}</div>`;
}
function pageProjects() {
  return `<div class="page"><div class="ph"><div><h1>Projects</h1><p>Folders in <code>projects/</code>. Each has an <code>AGENTS.md</code> that every agent reads.</p></div>
    <div class="acts"><button class="btn primary sm" data-act="newproject">${ic("plus")}New project</button></div></div>
    <div class="grid-cards">${state.projects.map((p) => `<div class="card gc" data-proj="${esc(p.slug)}"><div class="gh"><span class="avatar lg" style="--c:${projColor(p.slug)}">${ic("folder")}</span>
      <div><b>${esc(p.title)}</b><small>${esc(p.rel)}</small></div>${state.project === p.slug ? `<span class="pill running">Selected</span>` : ""}</div>
      ${p.description ? `<p>${esc(p.description)}</p>` : ""}
      <div class="prog"><div class="bar"><span style="width:${p.tasks ? Math.round(p.by_status.done / p.tasks * 100) : 0}%"></span></div><b>${p.by_status.done}/${p.tasks}</b></div>
      <div class="statmini"><span><b>${p.by_status.todo}</b> todo</span><span><b>${p.by_status.in_progress}</b> in progress</span><span><b>${p.by_status.review}</b> review</span><span>updated ${ago(p.mtime, " ago")}</span></div>
      <div class="acts"><button class="btn ghost xs" data-proj="${esc(p.slug)}">View tasks</button><button class="btn ghost xs" data-proj-chats="${esc(p.slug)}">Chats</button><button class="btn ghost xs" data-go="files/${esc(p.rel)}">Open folder</button>
      <button class="btn soft xs" data-act="projectsession" data-project="${esc(p.slug)}">New session</button></div></div>`).join("")
      || `<div class="blank">No projects yet. Create one to group tasks and give agents shared context.</div>`}</div></div>`;
}
function connectedMachines() {
  const groups = new Map();
  for (const node of state.nodes) {
    const key = typeof node.host_id === "string" && node.host_id.trim() ? node.host_id : node;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(node);
  }
  return [...groups.values()];
}
const chatgptLaunches = new Set();
async function launchChatgpt(button) {
  const node = button.dataset.node;
  if (chatgptLaunches.has(node) || !state.nodes.some((item) => item.name === node && item.desktop_launch === true)) return;
  chatgptLaunches.add(node);
  button.disabled = true;
  try {
    const result = await post(`/api/nodes/${encodeURIComponent(node)}/launch-chatgpt`, {});
    if (result?.status !== "requested") throw new Error("Windows did not confirm the ChatGPT launch request.");
    toast("Windows accepted the ChatGPT launch request.");
  } catch (error) {
    toast(error.message, true);
  } finally {
    chatgptLaunches.delete(node);
    $$('[data-act="launchchatgpt"]').forEach((control) => {
      if (control.dataset.node === node) control.disabled = false;
    });
    refresh().catch(() => {});
  }
}
function agentMachineNode(n, sessions, grouped = false) {
  const count = sessions.filter((s) => s.node === n.name).length;
  const launch = n.desktop_launch === true ? `<button type="button" class="btn ghost xs" data-act="launchchatgpt"
    data-node="${esc(n.name)}"${chatgptLaunches.has(n.name) ? " disabled" : ""}>${ic("gpt")} Launch ChatGPT</button>` : "";
  const presets = n.tmux ? n.presets.map((p) => `<button class="btn ghost xs" data-start="${esc(n.name)}|${esc(p)}">${avatar(p, "xs")} Start ${esc(AGENTS[p]?.label || p)}</button>`).join("") : "";
  return `<div class="gh"><span class="avatar ${grouped ? "sm" : "lg"}" style="--c:var(--accent)">${ic(osIcon(n.os))}</span>
    <div><b>${esc(n.name)}</b><small>${esc(nodeOsName(n))}${grouped ? "" : " · " + esc(n.hostname || "")}</small></div><span class="pill running">Online</span></div>
    <div class="tags"><span class="tag plain">${count} open</span>${n.tmux ? `<span class="tag plain">tmux</span>` : ""}${(n.gui || []).map((g) => `<span class="tag plain">${esc(g)}</span>`).join("")}</div>
    ${launch || presets ? `<div class="acts">${launch}${presets}</div>` : ""}`;
}
function pageAgents() {
  const ag = agentsRunning();
  const machines = connectedMachines().map((nodes) => {
    const node = nodes[0];
    if (nodes.length === 1)
      return `<div class="card gc" style="cursor:default">${agentMachineNode(node, ag)}</div>`;
    return `<div class="card gc machine-group" style="cursor:default"><div class="gh"><span class="avatar lg" style="--c:var(--accent)">${ic("server")}</span>
      <div><b>${esc(node.host_id)}</b></div></div>
      ${nodes.map((n) => `<div class="machine-node">${agentMachineNode(n, ag, true)}</div>`).join("")}</div>`;
  }).join("") || `<div class="blank">No machines connected. <a href="#setup">Set up a machine</a></div>`;
  const sessions = ag.slice().sort((a, b) => (b.activity || 0) - (a.activity || 0)).map((s) => {
    const task = runningTaskLabel(s);
    const m = runningIdentity(s);
    const detail = [m.handle && memberTerminal(m), runningModel(s), s.kind === "gui" ? "Desktop app" : s.node].filter(Boolean).join(" · ");
    return `<div class="card gc" data-go="${sessHash(s.node, s.id)}"><div class="gh">${avatar(s, "lg")}
      <div><b title="${esc(memberDisplay(m))}">${memberMarkup(m)}</b><small title="${esc(detail)}">${esc(detail)}</small></div>
      <span class="pill ${sessState(s)}">${STATE_LABEL[sessState(s)]}</span>
      ${hasTerminal(s) ? `<button type="button" class="icon-btn" data-go="${sessHash(s.node, s.id)}?tab=chat"
        aria-label="Open chat with ${esc(runningName(s))}" title="Open chat">${ic("chat")}</button>` : ""}</div>
      ${s.isolation_id ? `<div class="foot">${ic("shield")}Isolated agent · ${esc(s.isolation_pending || 0)} pending</div>` : ""}
      ${task ? `<div class="foot">${ic("tasks")}<b class="running-line" title="${esc(task)}">${esc(task)}</b></div>` : ""}
      ${s.cwd ? `<div class="foot">${ic("folder")}<code class="running-line" title="${esc(s.cwd)}">${esc(runningFolder(s))}</code></div>` : ""}
      ${s.activity ? `<div class="foot">${ic("clock")} Last active ${ago(s.activity, " ago")}</div>` : ""}
      ${waitingForChat(s) ? `<div class="foot">${ic("link")} No verified chat yet</div>` : ""}</div>`;
  }).join("") || `<div class="blank">No open agent sessions.</div>`;
  return `<div class="page"><div class="ph"><div><h1>Agents</h1><p>Native agents on your machines${state.desktopApps ? " — terminal agents through tmux, desktop apps through GUI2TUI" : ", running in tmux"}.</p></div>
    <div class="acts"><a class="btn ghost sm" href="#history">${ic("clock")}Past sessions</a><button class="btn primary sm" data-act="newagent">${ic("plus")}Start an agent</button></div></div>
    ${secH("Sessions", true)}<div class="grid-cards">${sessions}</div>
    <div id="recent-exchanges"></div>${secH("Direct calls · latest 12")}${callsCard()}
    <div class="setup-section-heading">${secH("Machines", true)}<a class="btn ghost xs" href="#setup">${ic("settings")}Machine setup</a></div>
    <div class="grid-cards">${machines}</div></div>`;
}
async function loadAgentExchanges(box) {
  const data = await api("/api/task-exchanges?view=recent", {cache:"no-store"}).catch(()=>null);
  if (!box.isConnected) return;
  const rows = data?.items;
  const total = Number(data?.total ?? rows?.length);
  const label = !total ? "Task assignments" : total > 4 ? "Task assignments · latest 4 of " + total : "Task assignments · " + total;
  const list = rows?.slice(0,4).map(x => `<a class="wi" href="${taskPageHash(x.task)}">
    <div class="txt"><div class="a"><span>${esc(x.from)} → ${esc(x.to)}</span>
    <span class="pill ${x.status === "delivered" ? "idle" : TP_EXCHANGE_ACTIVE.has(x.status) ? "busy" : "attention"}">${esc(TP_EXCHANGE_STATUS[x.status] || x.status)}</span></div>
    <div class="b">${esc(x.task)} · ${esc(x.title)} · ${esc(ago(x.updated," ago"))}</div></div>${ic("chev","arrow")}</a>`).join("");
  box.innerHTML = `<div class="setup-section-heading">${secH(label,true)}<a class="btn ghost xs" href="#handoffs">View all</a></div>
    <div class="card"><div class="card-b wl">${list || `<div class="empty-w">${rows ? "No shared task assignments." : "Task assignments unavailable."}</div>`}</div></div>`;
}
function callLabel(ref) {
  if (!ref) return { label: "Unknown caller", node: "" };
  const [node, id] = ref.split("/"), s = state.sessions.find((x) => x.node === node && x.id === id);
  return { label: s ? runningName(s) : id, node, s };
}
function callsCard() {
  const c = state.calls;
  if (!c) return `<div class="blank">Agent calls are unavailable.</div>`;
  const rows = [...c.active, ...c.recent].slice(0, 12).map((x) => {
    const a = callLabel(x.caller), b = callLabel(x.target);
    const st = x.status === "running" ? `<span class="pill busy">Running</span>` : x.status === "done" ? `<span class="pill running">Answered</span>`
      : x.status === "submitting" ? `<span class="pill attention">Submitting</span>`
      : `<span class="pill attention">${esc(x.status.replace("_", " "))}</span>`;
    return `<div class="wi" ${b.s ? `data-go="${sessHash(b.s.node, b.s.id)}"` : ""}><span class="pair">${a.s ? avatar(a.s, "sm") : `<span class="avatar sm">${ic("user")}</span>`}${ic("right", "arrow")}${b.s ? avatar(b.s, "sm") : `<span class="avatar sm">${ic("terminal")}</span>`}</span>
      <div class="txt"><div class="a"><span>${esc(a.label)} <span class="muted">${esc(a.node)}</span> → ${esc(b.label)} <span class="muted">${esc(b.node)}</span></span>${st}${x.depth > 1 ? `<span class="tag plain">depth ${x.depth}</span>` : ""}</div>
      <div class="b">${esc(x.text)}${x.reply ? ` — <b>${esc(x.reply)}</b>` : ""}</div></div><span class="t">${ago(x.started, " ago")}</span></div>`;
  }).join("");
  return `<div class="card"><div class="card-b wl" style="padding-top:8px">${rows || '<div class="empty-w">No recent direct calls. Task assignments are shown separately.</div>'}</div></div>`;
}
/* ---------- history: past sessions ---------- */
const histTitle = (h) => h.title || (h.prompt || "").replace(/^\[AIHub call[^\]]*\]\s*/, "").split("\n")[0] || h.id;
const HISTORY_PAGE_SIZE = 120;
function histRows(q) {
  // Chats of AIHub projects only (the hub filters), grouped by project; one quiet line each, click to read.
  const groups = new Map();
  for (const [i, h] of state.history.entries()) {
    if (h.error) continue;
    const key = h.project || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push([i, h]);
  }
  const order = [...state.projects.map((p) => p.slug), ""].filter((slug) => groups.has(slug))
    .concat([...groups.keys()].filter((slug) => slug && !state.projects.some((p) => p.slug === slug)));
  const row = ([i, h]) => {
    const task = h.task && state.tasks.find((t) => t.id === h.task);
    return `<div class="wi hrow" data-hist="${i}">${avatar(h.agent, "sm")}
      <div class="txt"><div class="a"><span>${esc(histTitle(h))}</span></div>
        <div class="b">${h.task ? `<span class="tag plain" title="${esc(task?.title || "")}">${esc(h.task)}</span> ` : ""}${esc(agentInfo(h.agent).label)} · ${esc(h.node)}${h.node_online === false ? " · offline copy" : ""}</div></div>
      ${h.running ? `<span class="sd busy" title="Running now"></span>` : ""}<span class="t">${ago(h.mtime, " ago")}</span></div>`;
  };
  return order.map((slug) => `<div class="hgroup"><div class="hgroup-h">${pdot(slug)}<b>${esc(projTitle(slug))}</b>
      <span class="muted small">${groups.get(slug).length}</span></div>${groups.get(slug).map(row).join("")}</div>`).join("")
    || `<div class="empty-w">${q ? "No matching chats." : "No project chats yet. Chats of agents working in a project folder or on a task appear here."}</div>`;
}
function bindHistory(root) {
  $$("[data-hist]", root).forEach((r) => (r.onclick = () => previewSession(state.history[+r.dataset.hist])));  // Resume/Open are in the reader
  hydrateIcons(root);
}
function pageHistory() {
  return `<div class="page" id="history-page"><div class="ph"><div><h1>History</h1><p>Agent chats of your projects: in a project folder or on one of its tasks. Readable even when their machine is offline.</p></div>
    <div class="acts"><label class="hsearch">${ic("search")}<input id="hist-q" aria-label="Filter chats" placeholder="Filter by title or prompt…"></label>
      <button type="button" class="btn ghost sm" id="hist-refresh">Refresh</button></div></div>
    <div class="card"><div class="card-b wl" id="hist-list" style="padding-top:8px"><div class="empty-w">Loading chats…</div></div>
      <div class="card-b hidden" id="hist-pagination"><button type="button" class="btn ghost sm" id="hist-more">Load older chats</button></div></div></div>`;
}
function bindHistoryPage(root) {
  const box = $("#hist-q", root), list = $("#hist-list", root), more = $("#hist-more", root);
  let generation = 0, delay;
  async function load(extend = false) {
    const request = ++generation, q = box.value.trim();
    more.disabled = true;
    try {
      const params = new URLSearchParams({q, limit: HISTORY_PAGE_SIZE, offset: extend ? state.history.length : 0});
      if (state.project) params.set("project", state.project === GENERAL ? "" : state.project);  // the project picker
      const rows = await api(`/api/history?${params}`);
      if (!root.isConnected || generation !== request) return;
      state.history = extend ? [...state.history, ...rows] : rows;
      list.innerHTML = histRows(q);
      $("#hist-pagination", root).classList.toggle("hidden", rows.length < HISTORY_PAGE_SIZE);
      bindHistory(list);
    } catch (error) {
      if (root.isConnected && generation === request) toast(error.message, true);
    } finally {
      if (generation === request) more.disabled = false;
    }
  }
  box.oninput = () => {
    generation++;
    more.disabled = true;
    clearTimeout(delay);
    delay = setTimeout(() => load(), 200);
  };
  $("#hist-refresh", root).onclick = () => load();
  more.onclick = () => load(true);
  load();
}
async function resumeSession(h) {
  try {
    toast(`Resuming on ${h.node}…`);
    const s = await post(`/api/nodes/${encodeURIComponent(h.node)}/resume`, { path: h.path });
    await refresh(); location.hash = sessHash(s.node, s.id);
  } catch (e) { toast(e.message, true); }
}
let historyPreviewRequest = 0, redrawHistoryTranslation = null;
async function previewSession(h, before) {
  state.panel = "history";
  const request = ++historyPreviewRequest, route = location.hash;
  const q = new URLSearchParams({ path: h.path, limit: "150" }); if (before !== undefined) q.set("before", before);
  let r;
  try { r = await api(`/api/nodes/${encodeURIComponent(h.node)}/history?${q}`); } catch (e) { return toast(e.message, true); }
  if (request !== historyPreviewRequest || location.hash !== route || state.panel !== "history") return;
  const revision = r.messages_revision ?? r.revision;
  if (before !== undefined && revision !== state.pvRevision) return previewSession(h);
  const msgs = before !== undefined && state.pvMsgs ? [...r.messages, ...state.pvMsgs] : r.messages;
  state.pvMsgs = msgs; state.pvRevision = revision;
  state.pvWork = h.agent === "agy" && !h.isolation_id ? mergeGeminiWork(before === undefined ? [] : state.pvWork, r, r.first) : [];
  const online = (r.node_online ?? h.node_online) !== false;
  const action = online && h.running ? `<a class="btn soft sm" href="${sessHash(h.node, h.running)}">Open</a>`
    : online && h.resumable && !h.isolation_id ? `<button class="btn primary sm" id="pv-resume">Resume</button>` : "";
  showPanel(`<div class="pn-h">${avatar(h.agent, "sm")}<b title="${esc(histTitle(h))}">${esc(r.title || histTitle(h))}</b>${action}<button class="icon-btn sm" id="pn-x">${ic("x")}</button></div>
    <div class="pv-meta"><div>${esc(agentInfo(h.agent).label)} on <b>${esc(h.node)}</b> · ${r.total} messages${r.saved ? ` · Saved ${ago(r.saved_at, " ago")}` : ""}${online ? "" : " · Source offline"}</div><div><code>${esc(h.cwd)}</code></div></div>
    <div class="pv-chat"></div>`);
  if ($("#pv-resume")) $("#pv-resume").onclick = () => resumeSession(h);
  const chat = $(".pv-chat", $("#panel"));
  redrawHistoryTranslation = () => {
    if (!chat.isConnected || location.hash !== route || state.panel !== "history") return;
    const mode = translationEnabled() ? translationMode(JSON.stringify(["history", h.node, h.path, revision])) : null;
    chat.innerHTML = (r.has_more ? `<div class="earlier"><button class="btn ghost xs" id="pv-earlier">Load earlier messages</button></div>` : "")
      + renderMessages(msgs, "", h.agent, false, mode, r.first, false, () => chatFileDir(h));
    if (state.pvWork.length) updateGeminiWork(chat, state.pvWork);
    if ($("#pv-earlier", chat)) $("#pv-earlier", chat).onclick = () => previewSession(h, r.first);
    bindMessageTranslations(chat, msgs, mode, r.first, refreshChatTranslationDisplay);
  };
  redrawHistoryTranslation();
  if (before === undefined) $("#panel").scrollTop = $("#panel").scrollHeight;
}
function asyncPage(title, loader) {
  const route0 = state.route;
  const quiet = liveRedrawing && $("#view .page");  // a live redraw keeps what is shown until the new content is ready
  loader().then((html) => { if (state.route !== route0) return; $("#view").innerHTML = html; hydrateIcons($("#view")); bindView(); })
    .catch((e) => toast(e.message, true));
  return quiet ? $("#view").innerHTML : `<div class="page"><div class="ph"><div><h1>${title}</h1><p class="muted">Loading…</p></div></div></div>`;
}
const isImg = (n) => /\.(png|jpe?g|gif|webp|svg)$/i.test(n);
// Only the Workspace browser adds linked records. Files, uploads and attachment pickers
// continue to use the real /api/fs paths, including when a linked file has the same name.
function workspaceCount(row) {
  if (row.linked === null) return row.name === "artifacts" ? "Open to review" : "Open to check";
  const kinds = {artifacts:["deliverable", "deliverables"], handoffs:["exchange", "exchanges"],
    memory:["memory", "memories"], tasks:["task", "tasks"]};
  const counts = row.linked === row.items && Object.hasOwn(kinds, row.name) ? kinds[row.name] : ["item", "items"];
  return `${Number(row.items)} ${counts[row.items === 1 ? 0 : 1]}`;
}

const folderRoute = rel => rel.split("/").map(encodeURIComponent).join("/");
const workspacePath = rel => "files/" + folderRoute(rel);
function workspaceCrumbs(path) {
  if (!path) return "";
  const parts = path.split("/");
  const crumbs = [`<a href="#files">Workspace</a>`, ...parts.map((part, i) =>
    i === parts.length-1 ? `<span aria-current="page">${esc(part)}</span>` :
      `<a href="#${esc(workspacePath(parts.slice(0,i+1).join("/")))}">${esc(part)}</a>`)];
  return `<nav class="crumbs" aria-label="Workspace path">${crumbs.join(ic("chev"))}</nav>`;
}

function pageFiles() {
  const path = state.route.slice("files".length + 1).replace(/\/+$/, "");
  const current = $("#workspace-page");
  if (current?.dataset.folder === path) {
    current.reloadFiles();
    return;
  }
  return `<div class="page" id="workspace-page" data-folder="${esc(path)}" data-project="">
    <div class="ph"><div><h1>Workspace</h1>${workspaceCrumbs(path)}</div>
      <div class="acts">
        <label class="hsearch">${ic("search")}<input type="search" placeholder="Search this folder" aria-label="Search this folder"></label>
        ${path === "memory" ? `<button type="button" class="btn ghost sm" id="memory-add">${ic("plus")}Add memory</button>` : ""}
        <button type="button" class="btn ghost sm" data-act="upload" data-dir="${esc(path)}" title="Upload to the shared folder">${ic("upload")}${path === "memory" ? "Upload shared file" : "Upload"}</button>
      </div>
    </div>
    <div class="card ws-files">
      <div class="ws-head"><span>Name</span><span>Details</span><span>Modified</span></div>
      <div class="ws-status"></div>
      <div class="ws-entries"><div class="empty-w">Loading…</div></div>
    </div></div>`;
}

// A linked entry has an original file path or an in-app action. Never invent a
// filesystem path for a private memory or an exchange.
function workspaceEntries(path, files, linked) {
  const rows = files.map(file => ({...file, rel:[path, file.name].filter(Boolean).join("/")}));
  if (path === "artifacts") {
    for (const file of linked) {
      if (state.tracking && !file.project) continue;
      rows.push({...file, source:fileParent(file.rel), linked:true});
    }
  } else if (path === "tasks") {
    const byPath = new Map(rows.map(r => [r.rel, r]));
    for (const t of state.tasks) {
      if (!t.rel) continue;
      let row = byPath.get(t.rel);
      if (!row && t.rel.startsWith("projects/")) {
        row = {rel:t.rel, mtime:t.mtime, linked:true};
        rows.push(row);
      }
      if (row && !row.dir) Object.assign(row, {name:base(t.rel), source:t.title, task:t.id,
        project:t.project, info:projTitle(t.project)});
    }
  } else if (path === "handoffs") {
    for (const x of linked) {
      const {from,to,label} = handoffInfo(x);
      rows.push({name:`${from} → ${to}`, source:[x.task,x.title].filter(Boolean).join(" · "),
        task:x.task, exchange:x, mtime:x.updated || x.created, info:label});
    }
  } else if (path === "memory") {
    for (const m of linked) rows.push({name:m.text,
      source:[m.project ? projTitle(m.project) : "Global", memoryKind(m)].join(" · "),
      memory:m, mtime:m.updated, info:m.status === "pending" ? (memoryChange(m) || "Needs review") :
        m.isolated ? "Isolated access" : "Active"});
  }
  for (const r of rows) {
    if (r.dir) {
      const stats = !path && state.stats.find(s => s.name === r.name);
      r.info = stats ? workspaceCount(stats) : "Folder";
      // The on-disk directory mtime doesn't reflect changes in a linked index.
      if (stats?.linked || stats?.linked === null) r.mtime = 0;
    } else if (!r.info) r.info = fmtSize(r.size);
    r.search = [r.name, r.source, r.info, r.task, r.project].filter(Boolean).join(" ").toLowerCase();
  }
  return rows.sort((a,b) => Number(!!b.dir) - Number(!!a.dir));
}

const workspaceTime = new Intl.DateTimeFormat(undefined, {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false});
function workspaceRow(r, index, path) {
  const [icon, color] = r.dir ? ["folder","#e0a32e"] : r.exchange ? ["handoff","#0d9488"] :
    r.memory ? ["brain","#8964ce"] : r.task && path === "tasks" ? ["tasks","#2563eb"] :
    isImg(r.name) ? ["image","#ea8a1a"] : ["file","#2563eb"];
  const go = r.dir && esc(workspacePath(r.rel));
  const attr = r.dir ? `href="#${go}" data-go="${go}"` : r.memory ? `data-memory="${esc(r.memory.id)}"` :
    r.exchange ? `data-exchange="${esc(r.exchange.id)}"` : `data-preview="${esc(r.rel)}"`;
  const tag = r.dir ? "a" : "button";
  const date = toSec(r.mtime) ? new Date(toSec(r.mtime)*1000) : null;
  const pending = r.memory?.status === "pending";
  const task = r.task ? `<a class="icon-btn" href="${taskPageHash(r.task)}" title="Open task ${esc(r.task)}" aria-label="Open task ${esc(r.task)}">${ic("chat")}</a>` : "";
  const download = !r.dir && r.rel ? `<a class="icon-btn" href="${esc(fsUrl(r.rel))}" download aria-label="Download ${esc(r.name)}" title="Download">${ic("download")}</a>` : "";
  let actions = task + download;
  if (r.memory) {
    actions = (pending && !memoryChange(r.memory) ? `<button class="icon-btn ws-approve" data-approve title="Approve" aria-label="Approve">${ic("check")}</button>` : "")
      + `<button class="icon-btn danger" data-forget title="${pending ? "Dismiss" : "Forget"}" aria-label="${pending ? "Dismiss" : "Forget"}">${ic("trash")}</button>`;
  } else if (!r.dir && !r.linked && (path === "artifacts" || path.startsWith("artifacts/"))) {
    actions += `<button class="icon-btn" data-replace="${esc(r.name)}" title="Replace" aria-label="Replace ${esc(r.name)}">${ic("upload")}</button>`;
  }
  return `<div class="fs-row" data-row="${index}"${r.linked ? " data-linked" : ""}>
    <${tag} class="ws-main" ${attr} title="${esc(r.rel || r.name)}">
      <span class="ws-title"><span class="avatar sm" style="--c:${color}">${ic(icon)}</span>
        <span class="nm"><span dir="auto">${esc(r.name)}</span>${r.source ? `<small dir="auto">${esc(r.source)}</small>` : ""}</span>
      </span>
      <span class="sz${pending ? " ws-pending" : ""}">${esc(r.info)}</span>
      ${date ? `<time class="ws-date" datetime="${date.toISOString()}" title="${esc(date.toLocaleString())}"><span>${esc(workspaceTime.format(date))}</span><span>${ago(r.mtime," ago")}</span></time>` : '<span class="ws-date">—</span>'}
      ${r.dir ? ic("chev") : ""}
    </${tag}>
    ${actions ? `<span class="ws-actions">${actions}</span>` : ""}
  </div>`;
}

function bindWorkspace(page) {
  const path = page.dataset.folder, search = $('input[type="search"]', page);
  const list = $(".ws-entries", page), status = $(".ws-status", page);
  const endpoint = new Map([["memory","memories"],["artifacts",state.tracking ? "tracked-artifacts" : "project-artifacts"],["handoffs","task-exchanges"]]).get(path);
  const replacing = new Set();
  let rows = [], ticket = 0;
  function draw() {
    const q = search.value.trim().toLowerCase();
    const html = rows.map((r,i) => !q || r.search.includes(q) ? workspaceRow(r,i,path) : "").join("");
    list.innerHTML = html || (status.textContent ? "" :
      `<div class="empty-w">${q ? "No matching items." : "This folder is empty."}</div>`);
  }
  async function load(review = false) {
    const request = ++ticket;
    const [folder, index] = await Promise.all([
      api("/api/fs?path=" + encodeURIComponent(path), {cache:"no-store"}).catch(() => null),
      path === "artifacts" && review === true ? post("/api/project-artifacts/review", {}).catch(() => null) :
        endpoint ? api("/api/" + endpoint, {cache:"no-store"}).catch(() => null) : null
    ]);
    if (request !== ticket || !page.isConnected) return;
    const errors = [];
    if (!folder) errors.push("Shared files are unavailable.");
    if (endpoint && (!Array.isArray(index?.items) || index.status === "unavailable"))
      errors.push("Linked items are unavailable.");
    const retry = path === "artifacts" && index?.status === "unavailable"
      ? '<button class="btn ghost xs" data-review title="Uses Codex quota to check filenames and task goals">Review again</button>'
      : '<button class="btn ghost xs">Retry</button>';
    status.innerHTML = errors.length ? `<div role="alert">${errors.join(" ")} ${retry}</div>` :
      index?.status === "reviewing" ? '<div role="status">Reviewing project deliverables…</div>' : "";
    rows = workspaceEntries(path, folder?.items || [], index?.items || []);
    draw();
  }
  status.onclick = e => {
    const button = e.target.closest("button");
    if (!button) return;
    button.disabled = true;
    load(button.hasAttribute("data-review"));
  };
  search.oninput = draw;
  page.reloadFiles = page.reloadMemories = load;
  const add = $("#memory-add", page);
  if (add) add.onclick = () => memoryDialog(page, null, "add", "");
  list.onclick = async e => {
    const button = e.target.closest("button");
    if (!button) return;
    const r = rows[button.closest(".fs-row").dataset.row];
    if (button.hasAttribute("data-replace")) {
      chooseArtifactReplacement(r.name, async file => {
        if (!page.isConnected || replacing.has(r.name)) return;
        replacing.add(r.name);
        button.disabled = true;
        try {
          if (await replaceSharedArtifact(path, r.name, file, null) && page.isConnected) await load();
        } catch (err) { toast(err.message, true); }
        finally { button.disabled = false; replacing.delete(r.name); }
      });
    } else if (r.exchange) {
      showHandoff(page, {x:r.exchange, label:r.info});
    } else if (button.hasAttribute("data-approve")) {
      button.disabled = true;
      try {
        await send("PATCH", "/api/memories/" + encodeURIComponent(r.memory.id), {status:"active"});
        if (page.isConnected) await load();
      } catch (err) { toast(err.message, true); button.disabled = false; }
    } else if (r.memory) {
      const action = button.hasAttribute("data-forget") ? "forget" : memoryChange(r.memory) ? "review" : "edit";
      memoryDialog(page, r.memory, action, r.memory.project, rows.map(x => x.memory).filter(Boolean));
    } else previewFile(r.rel);
  };
  load();
}

const translationSettingsPath = "/api/settings/translation";
const translationSessions = new Map();
let translationSettings = null, translationSettingsError = "", translationSettingsRead = null;
let translationSettingsRevision = 0, translationGeneration = 0, translationSettingsSaving = false, translationSettingsTesting = false;
const translationEnabled = () => translationSettings?.configured === true && translationSettings.enabled === true;

function translationSettingsCard() {
  return `<section class="card" id="translation-settings"><div class="card-h">${ic("chat")}<h2>Translation</h2><span class="sub" id="translation-status" role="status">Checking…</span></div>
    <form class="card-b translation-settings" id="translation-form" autocomplete="off">
      <div class="translation-key-row"><label class="field"><span>API Key</span><input type="password" id="translation-key" autocomplete="new-password" spellcheck="false"></label>
      <label class="translation-enabled"><input type="checkbox" id="translation-enabled" disabled><span>Enable translation</span></label>
      <div class="translation-actions"><button type="button" id="translation-test" class="btn ghost sm" disabled>Test</button>
      <button type="submit" id="translation-save" class="btn primary sm" disabled>Save</button></div></div>
      <details id="translation-options"><summary>Connection options</summary><div class="translation-options">
        <label class="field"><span>Provider</span><select id="translation-provider"><option value="qwen">Qwen</option><option value="openai">OpenAI-compatible</option></select></label>
        <label class="field"><span>Base URL</span><input type="url" id="translation-base" spellcheck="false"></label>
        <label class="field"><span>Model</span><input id="translation-model" spellcheck="false"></label>
        <button type="button" id="translation-remove" class="btn ghost sm hidden">Remove API key</button>
      </div></details><div id="translation-setting-note" class="muted small" role="status"></div>
      <div id="translation-test-result" class="translation-test-result small" role="status"></div>
    </form></section>`;
}
function renderTranslationSettings(fill = false) {
  const form = $("#translation-form");
  if (!form) return;
  const configured = translationSettings?.configured === true;
  const busy = translationSettingsSaving || translationSettingsTesting;
  const enabled = $("#translation-enabled");
  $("#translation-status").textContent = translationSettings ? (configured ? "Configured" : "Not configured")
    : translationSettingsError ? "Unavailable" : "Checking…";
  $("#translation-remove").classList.toggle("hidden", !configured);
  $("#translation-remove").disabled = busy;
  for (const field of $$('input:not([type="checkbox"]), select', form)) {
    field.disabled = busy || (!translationSettings && field.id !== "translation-key");
  }
  if (fill && !translationSettingsTesting && translationSettings && (form.dataset.loaded !== "1" || form.dataset.dirty !== "1")) {
    enabled.checked = translationEnabled();
    $("#translation-provider").value = translationSettings.provider || "qwen";
    $("#translation-base").value = translationSettings.base_url || "";
    $("#translation-model").value = translationSettings.model || "";
    form.dataset.loaded = "1";
  }
  const hasKey = configured || Boolean($("#translation-key").value.trim());
  enabled.disabled = !translationSettings || busy || (!hasKey && !enabled.checked);
  $("#translation-test").disabled = !translationSettings || busy || !hasKey;
  $("#translation-save").disabled = !translationSettings || busy || (!hasKey && enabled.checked);
  const qwen = $("#translation-provider").value === "qwen";
  $("#translation-base").placeholder = qwen ? "https://dashscope.aliyuncs.com/compatible-mode/v1" : "https://api.openai.com/v1";
  $("#translation-model").placeholder = qwen ? "qwen-mt-flash" : "Enter the model ID for this endpoint";
  $("#translation-model").required = !qwen;
  if (translationSettingsError) $("#translation-setting-note").textContent = translationSettingsError;
}
function applyTranslationSettings(settings) {
  if (typeof settings?.configured !== "boolean") throw new Error("Translation settings are unavailable.");
  const stamp = (value) => value && JSON.stringify([value.configured, value.enabled === true, value.provider, value.base_url, value.model, value.version]);
  const changed = stamp(translationSettings) !== stamp(settings);
  translationSettings = settings;
  translationSettingsError = "";
  if (changed) {
    ++translationGeneration;
    translationSessions.clear();
    refreshChatTranslationDisplay();
    if (taskGroupCurrent(state.taskId)) renderTaskGroup(state.taskId);
  }
  renderTranslationSettings(true);
}
function loadTranslationSettings() {
  if (translationSettingsSaving) return null;
  if (translationSettingsRead) return translationSettingsRead;
  const revision = translationSettingsRevision;
  translationSettingsRead = api(translationSettingsPath).then((settings) => {
    if (revision !== translationSettingsRevision) return false;
    applyTranslationSettings(settings);
    return true;
  }).catch((error) => {
    if (revision !== translationSettingsRevision) return false;
    translationSettingsError = error.message;
    renderTranslationSettings();
    return false;
  }).finally(() => { translationSettingsRead = null; });
  return translationSettingsRead;
}
function bindTranslationSettings() {
  const form = $("#translation-form");
  if (!form || form.onsubmit) return;
  const testResult = $("#translation-test-result", form);
  const connection = () => ({api_key: $("#translation-key", form).value, provider: $("#translation-provider", form).value,
    base_url: $("#translation-base", form).value.trim(), model: $("#translation-model", form).value.trim()});
  const clearTest = () => {
    testResult.textContent = "";
    testResult.classList.remove("bad");
  };
  renderTranslationSettings(true);
  loadTranslationSettings();
  form.oninput = (event) => {
    form.dataset.dirty = "1";
    $("#translation-setting-note").textContent = "";
    if (event.target.id !== "translation-enabled") clearTest();
    renderTranslationSettings();
  };
  $("#translation-provider").onchange = () => {
    $("#translation-base").value = "";
    $("#translation-model").value = "";
    form.dataset.dirty = "1";
    clearTest();
    renderTranslationSettings();
  };
  $("#translation-test").onclick = async () => {
    if ($("#translation-test", form).disabled || translationSettingsSaving || translationSettingsTesting) return;
    const options = connection(), key = options.api_key.trim();
    const redact = (text) => key ? text.replaceAll(key, "[redacted]") : text;
    const generation = translationGeneration;
    translationSettingsTesting = true;
    clearTest();
    testResult.textContent = "Testing translation…";
    renderTranslationSettings();
    try {
      const result = await post(translationSettingsPath + "/test", options);
      if (!form.isConnected) return;
      if (!key && generation !== translationGeneration) throw new Error("The saved connection changed. Run Test again.");
      if (typeof result?.en !== "string" || !result.en.trim() || typeof result.zh !== "string" || !result.zh.trim())
        throw new Error("The translation test did not return both examples.");
      testResult.innerHTML = `<strong>Translation test passed</strong><dl class="kv"><dt>English</dt><dd lang="en">${esc(redact(result.en))}</dd>
        <dt>Chinese</dt><dd lang="zh">${esc(redact(result.zh))}</dd></dl>`;
    } catch (error) {
      if (form.isConnected) {
        testResult.classList.add("bad");
        testResult.textContent = redact(error.message);
      }
    } finally {
      translationSettingsTesting = false;
      renderTranslationSettings(true);
    }
  };
  async function saveSettings(data) {
    if (translationSettingsSaving || translationSettingsTesting) return;
    translationSettingsSaving = true;
    ++translationSettingsRevision;
    clearTest();
    renderTranslationSettings();
    try {
      const settings = await send("PATCH", translationSettingsPath, data);
      form.dataset.dirty = "";
      $("input[type=password]", form).value = "";
      applyTranslationSettings(settings);
      if (form.isConnected) $("#translation-setting-note").textContent = "Saved.";
    } catch (error) {
      if (form.isConnected) $("#translation-setting-note").textContent = error.message;
    } finally {
      translationSettingsSaving = false;
      renderTranslationSettings();
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    if ($("#translation-save").disabled) return;
    saveSettings({...connection(), enabled: $("#translation-enabled", form).checked});
  };
  $("#translation-remove").onclick = () => {
    if (confirm("Remove the translation API key?")) saveSettings({api_key: null});
  };
}
function pageSettings() {
  const url = location.origin;
  const machines = connectedMachines();
  const details = (n) => `<dl class="kv" style="padding:10px 0;border-top:1px solid var(--line)"><dt>${esc(n.name)}</dt><dd>${esc(nodeOsName(n))} · ${esc(n.hostname)} · connected ${ago(n.connected_at, " ago")}</dd>
    <dt>Workspace mount</dt><dd><code>${esc(n.workspace || "— (not mounted)")}</code></dd><dt>Agent presets</dt><dd>${esc(n.presets.join(", ") || "—")}</dd>${state.desktopApps ? `<dt>Desktop apps</dt><dd>${esc((n.gui || []).join(", ") || "—")}</dd>` : ""}</dl>`;
  return `<div class="page"><div class="ph"><div><h1>Settings</h1><p>How your machines and agents connect to this hub.</p></div></div><div class="dash">
    ${translationSettingsCard()}
    <div class="card"><div class="card-h">${ic("server")}<h2>Machines</h2><span class="sub">${machines.length} connected ${machines.length === 1 ? "host" : "hosts"}</span></div><div class="card-b">
      ${machines.map((nodes) => nodes.length === 1 ? details(nodes[0])
        : `<section class="settings-machine-group"><h3>${esc(nodes[0].host_id)}</h3>${nodes.map(details).join("")}</section>`).join("") || `<div class="empty-w">None yet.</div>`}
    </div></div>
    <div class="card"><div class="card-h">${ic("settings")}<h2>Machine setup</h2><a class="btn ghost sm go" href="#setup">Open setup</a></div>
      <div class="card-b small">Register hosts, connect shared folders, and verify each node.</div></div>
    <div class="card"><div class="card-h">${ic("link")}<h2>Let agents use AIHub (MCP)</h2></div><div class="card-b small">
      Agents can message other agents, start agents, hand off, and read or update tasks. <code>ask_agent</code> waits for a reply by default. Set <code>wait=false</code> to send to an existing session and return after dispatch.
      <pre class="snip">claude mcp add --transport http --scope user aihub ${esc(url)}/mcp --header "Authorization: Bearer &lt;token&gt;"</pre>
      Optional: also send <code>X-AIHub-Caller: $AIHUB_CALLER</code> (AIHub sets this variable for agents it starts) so the hub can tell which agent is calling even if it forgets <code>call_id</code>.
      <pre class="snip"># ~/.codex/config.toml
[mcp_servers.aihub]
url = "${esc(url)}/mcp"
bearer_token_env_var = "AIHUB_TOKEN"</pre></div></div>
    ${state.calls ? `<div class="card"><div class="card-h">${ic("alert")}<h2>Agent permissions</h2><span class="sub">edit <code>[mcp]</code> in hub.toml</span></div><div class="card-b">
      <dl class="kv"><dt>Limits</dt><dd>call depth ≤ ${state.calls.limits.max_depth} · ≤ ${state.calls.limits.max_concurrent} calls at once · ${state.calls.limits.timeout}s timeout · no calls into a busy agent or back into the same chain</dd>
      ${state.calls.policies.map((p) => `<dt>${esc(p.name)}${p.main ? " token" : ""}</dt><dd>${p.allow.map((x) => `<span class="tag plain">${esc(x)}</span>`).join(" ")} on ${esc(p.nodes.join(", "))}</dd>`).join("")}</dl></div></div>` : ""}
    </div></div>`;
}

/* ---------- machine setup ---------- */
const SETUP_OS = { windows: "Windows", wsl: "WSL", macos: "macOS", linux: "Linux" };
const setupOs = (platform) => SETUP_OS[platform] || platform;
const setupOptions = (items, selected) => items.map(([key, label]) => `<option value="${esc(key)}"${key === selected ? " selected" : ""}>${esc(label)}</option>`).join("");
const setupTaskLink = (id, label = id) => id ? `<a class="btn ghost xs" href="${taskDetailHash(id)}">${ic("tasks")}${esc(label)}</a>` : "";
const setupWorkspaceVerified = (result) => result?.checks?.some((item) => item.name === "Workspace access" && item.status === "pass");
function setupMachinePath(machine, platform, path = machine.workspace) {
  if (!path || platform !== "wsl" || machine.platform !== "windows") return path || "";
  const drive = /^([a-z]):[\\/](.*)$/i.exec(path);
  return drive ? `/mnt/${drive[1].toLowerCase()}/${drive[2].replace(/\\/g, "/")}` : "";
}
const setupMountTool = (platform) => ({
  windows: "Mountain Duck", macos: "Mountain Duck", linux: "sshfs or rclone mount", wsl: "the Windows mount under /mnt or sshfs"
})[platform] || "your SFTP mount client";

function pageSetup() {
  return `<div class="page"><div class="ph"><div><h1>Machine setup</h1>
    <p>Connect your machines: find one on your network, run one command on it, and AIHub checks the rest.</p></div>
    <div class="acts"><a class="btn ghost sm" href="#agents">${ic("layers")}Agents</a>
      <button class="btn primary sm" type="button" data-act="connect">${ic("plus")}Connect a machine</button></div></div>
    <div id="setup-page"><p class="muted" role="status">Loading setup…</p></div></div>`;
}

async function loadMachineSetup(root) {
  try {
    const snapshot = await api("/api/setup");
    if (root.isConnected) renderMachineSetup(root, snapshot);
  } catch (e) {
    if (!root.isConnected) return;
    root.innerHTML = `<div class="card"><div class="card-b setup-empty"><p role="alert">${esc(e.message)}</p>
      <button class="btn ghost sm" type="button">Retry</button></div></div>`;
    $("button", root).onclick = () => loadMachineSetup(root);
  }
}

/* A menu entry that says what it does: label plus a one-line explanation. */
const setupMenuItem = (attrs, icon, label, hint, danger = false) =>
  `<button type="button" ${attrs}${danger ? ' class="danger"' : ""}>${ic(icon)}<span><b>${esc(label)}</b><small>${esc(hint)}</small></span></button>`;

/* One node: status lines (connection, shared workspace, agents, version) with the one action each needs;
 * everything else is in its ⋯ menu, each entry explained. */
function setupNodeCard(node, index, check) {
  const live = state.nodes.find((n) => n.name === node.name);
  const verified = setupWorkspaceVerified(check);
  const path = live?.workspace || node.workspace;
  const line = (ok, label, body, action = "") => `<div class="setup-line ${ok ? "ok" : "warn"}">
    <span class="mk">${ic(ok ? "check" : "alert")}</span><b>${label}</b><span class="grow">${body}</span>${action}</div>`;
  const agents = live ? nodeAgentTags(node.name) : (node.agents || []).map((a) => `<span class="tag plain">${esc(typeof a === "string" ? a : a.name)}</span>`).join("");
  const menu = moreMenu(`
    ${node.online && !node.local ? setupMenuItem(`data-node-update="${esc(node.name)}"`, "restore", "Update node", "Reinstall the current AIHub version there; settings stay") : ""}
    ${node.online ? setupMenuItem(`data-setup-check="${index}"`, "check", "Check workspace access", "Hub and node write and read a test file") : ""}
    ${node.online ? setupMenuItem(`data-node-rescan="${esc(node.name)}"`, "search", "Rescan agents", "Look again for installed agent CLIs") : ""}
    ${node.online ? "" : setupMenuItem(`data-setup-node-path="${index}"`, "folder", "Set workspace path", "For a node configured by hand")}
    ${setupMenuItem(`data-setup-config="${index}"`, "settings", "Show node.toml", "The config file, for setting a node up by hand")}
    ${node.task_id ? `<a href="${taskDetailHash(node.task_id)}">${ic("tasks")}<span><b>Setup checklist</b><small>Checks the hub ticks by itself</small></span></a>` : ""}
    ${node.online ? setupMenuItem(`data-node-revoke="${esc(node.name)}"`, "x", "Revoke token", "Disconnect it; it needs a new install link to return", true) : ""}
    ${setupMenuItem(`data-setup-remove="nodes|${esc(node.name)}|${esc(node.name)}"`, "trash", "Remove node", "Forget it in AIHub; the machine is not changed", true)}`,
    `More for ${node.name}`);
  return `<div class="setup-row">
    <div class="setup-row-top"><div><strong>${esc(node.name)}</strong><span class="sub muted">${esc(setupOs(node.platform))}</span></div>
      <span class="grow"></span><span class="pill ${node.online ? "running" : "idle"}">${node.online ? "Online" : "Offline"}</span>${menu}</div>
    ${node.online ? "" : `<div class="small muted">Not connected. Start the node on that machine, or connect it again (Connect a machine).</div>`}
    ${node.outdated ? line(false, "Older version", node.local ? `restart it on the hub: <code>systemctl restart aihub-node</code>`
      : node.update_error ? `automatic update failed: ${esc(node.update_error)}` : "some features need the current one",
      node.local ? "" : `<button class="btn primary xs" type="button" data-node-update="${esc(node.name)}">Update</button>`) : ""}
    ${line(verified, "Workspace", path ? `<code>${esc(path)}</code>${verified ? "" : ` <span class="muted">not verified</span>`}` : `<span class="muted">not found</span>`,
      node.online && !verified ? `<button class="btn ghost xs" type="button" data-ws-toggle>Fix…</button>` : "")}
    ${node.online && !verified ? `<div class="setup-fix hidden">${workspaceFixHTML(node.name)}</div>` : ""}
    ${line(Boolean(agents), "Agents", agents || `<span class="muted">none found</span>`,
      node.online ? `<button class="btn ${node.outdated ? "ghost" : "primary"} xs" type="button" data-node-configure="${esc(node.name)}">${ic("settings")}Configure</button>` : "")}
    <div class="small setup-check-summary" id="setup-check-summary-${index}"></div></div>`;
}

function renderMachineSetup(root, snapshot) {
  const { machines, nodes, spaces, connections, checks = [] } = snapshot;
  const workspace = spaces.find((space) => space.is_default);
  const nodeList = [];  // every node card on the page, indexed by its data-* attributes
  const machineCard = (machine, m) => {
    const own = nodes.filter((node) => node.machine_id === machine.id);
    const cards = own.map((node) => {
      const index = nodeList.push({ node, machine }) - 1;
      return setupNodeCard(node, index, checks.find((check) => check.node === node.name && check.space_id === workspace?.id));
    }).join("");
    return `<section class="card" data-machine="${m}">
      <div class="card-h">${ic("server")}<h2>${esc(machine.name)}</h2><span class="sub">${esc(setupOs(machine.platform))}</span>
        <span class="go">${moreMenu(`
          ${setupMenuItem(`data-setup-add-node="${m}"`, "plus", "Add a node by hand", "E.g. a second node (WSL beside Windows)")}
          ${setupMenuItem(`data-setup-default-path="${m}"`, "folder", "Default workspace path", machine.workspace ? `Now ${machine.workspace}; used for nodes added by hand` : "Used for nodes added by hand")}
          ${machine.task_id ? `<a href="${taskDetailHash(machine.task_id)}">${ic("tasks")}<span><b>Setup checklist</b><small>Checks the hub ticks by itself</small></span></a>` : ""}
          ${setupMenuItem(`data-setup-remove="machines|${esc(machine.id)}|${esc(machine.name)}"`, "trash", "Remove machine", "Forget it and its nodes in AIHub; the machine is not changed", true)}`,
          `More for ${machine.name}`)}</span></div>
      <div class="card-b setup-stack">
        ${cards || `<p class="small muted">No node yet. Use "Connect a machine" to install one.</p>`}
      </div></section>`;
  };
  root.innerHTML = `<div class="setup-actions">
    <button class="btn ghost sm" type="button" id="setup-add-machine" title="Register a machine by hand">${ic("plus")}Add by hand</button>
    <button class="btn ghost sm" type="button" id="setup-refresh">Refresh</button>
    ${machines.length || state.projects.some((item) => item.slug === snapshot.project) ? `<a class="btn ghost sm" href="#tasks" id="setup-tasks">${ic("tasks")}Setup tasks</a>` : ""}
  </div>
  ${machines.length ? "" : `<p class="muted">No machines yet. Click "Connect a machine".</p>`}
  <div class="setup-machines">${machines.map(machineCard).join("")}</div>
  <section class="card setup-spaces" id="shares-card"></section>
  <dialog class="dlg" id="setup-dialog" aria-labelledby="setup-dialog-title"></dialog>`;

  $$("[data-setup-remove]", root).forEach((button) => (button.onclick = async () => {
    const [kind, key, label] = button.dataset.setupRemove.split("|");
    const what = kind === "machines" ? `machine ${label} with its nodes` : `node ${label}`;
    if (!confirm(`Remove ${what} from AIHub? Its setup tasks go too; nothing on the machine itself is changed.`)) return;
    try {
      const next = await send("DELETE", `/api/setup/${kind}/${encodeURIComponent(key)}`, {});
      toast(`Removed ${label}`);
      refresh().catch(() => {});
      renderMachineSetup(root, next);
    } catch (e) { toast(e.message, true); }
  }));
  const taskList = $("#setup-tasks", root);
  if (taskList) taskList.onclick = () => setProject(snapshot.project);
  $("#setup-refresh", root).onclick = (e) => {
    e.currentTarget.disabled = true;
    loadMachineSetup(root);
  };
  const dialog = $("#setup-dialog", root);
  loadShares($("#shares-card", root));
  function save(resource, title, fields, label, body, after) {
    return setupDialog(dialog, title, fields, label, async (values) => {
      const next = await post(`/api/setup/${resource}`, body(values));
      if (!root.isConnected) return;
      refresh().catch(() => {});
      if (after) after(next, values);
      else renderMachineSetup(root, next);
    });
  }
  $("#setup-add-machine", root).onclick = () => save("machines", "Add machine", `
    ${setupField("Machine name", "name", { required: true })}
    ${setupSelect("Host platform", "platform", Object.entries(SETUP_OS).filter(([key]) => key !== "wsl"), "windows")}
    ${setupField("Local mount for the AIHub workspace", "workspace", { placeholder: "G:\\ or /Volumes/aihub",
      hint: `Optional. Where <b>Mountain Duck</b> mounts the workspace on this machine (SFTP <code>${esc(location.hostname)}</code>, folder <code>${esc(workspace?.location || "")}</code>). Use the same path as <code>workspace</code> in its node.toml.` })}`, "Add machine",
  (values) => values);
  $$("[data-setup-default-path]", root).forEach((button) => {
    const machine = machines[Number(button.dataset.setupDefaultPath)];
    button.onclick = () => save("connections", `Workspace mount on ${machine.name}`, `
      <p class="small muted">Where ${esc(setupMountTool(machine.platform))} mounts the hub workspace on ${esc(machine.name)}.
        AIHub suggests it for new nodes; edit existing nodes' paths on their cards.</p>
      ${setupField("Local mount path", "local_path", { value: machine.workspace, required: true })}`, "Save path",
    (values) => ({ ...values, machine_id: machine.id, space_id: workspace?.id || "default" }));
  });
  $$("[data-setup-add-node]", root).forEach((button) => (button.onclick = () => {
    const machine = machines[Number(button.dataset.setupAddNode)];
    const machineNodes = nodes.filter((node) => node.machine_id === machine.id);
    const platforms = machine.platform === "windows" ? ["windows", "wsl"] : [machine.platform];
    const platform = platforms.find((item) => !machineNodes.some((node) => node.platform === item)) || platforms[0];
    const suggested = (target) => {
      const prefix = `${machine.id}-${target}`;
      let name = prefix;
      for (let i = 2; nodes.some((node) => node.name === name); i++) name = `${prefix}-${i}`;
      return name;
    };
    const form = save("nodes", "Add node", `
      <p class="small muted">Connect this node to ${esc(machine.name)}.</p>
      ${setupSelect("Node platform", "platform", platforms.map((key) => [key, setupOs(key)]), platform)}
      ${setupField("Node name", "name", { value: suggested(platform), required: true })}
      ${setupField("Local workspace path on this node", "workspace", { value: setupMachinePath(machine, platform), required: true })}
      <div class="small muted" id="setup-mount-hint"></div>`, "Add node",
    (values) => ({ ...values, machine_id: machine.id }), (next, values) => {
      renderMachineSetup(root, next);
      const node = next.nodes.find((item) => item.name === values.name && item.machine_id === machine.id);
      if (node) showSetupConfig($("#setup-dialog", root), node, machine, next.connections);
    });
    const platformField = form.elements.platform;
    const updateMountHint = () => {
      $("#setup-mount-hint", form).textContent = `Mount the Hub workspace using ${setupMountTool(platformField.value)}.`;
    };
    updateMountHint();
    let previous = platform;
    platformField.onchange = () => {
      const { name, workspace: path } = form.elements;
      const next = platformField.value;
      if (name.value === suggested(previous)) name.value = suggested(next);
      if (path.value === setupMachinePath(machine, previous)) path.value = setupMachinePath(machine, next);
      previous = next;
      updateMountHint();
    };
  }));
  $$("[data-setup-config]", root).forEach((button) => {
    const { node, machine } = nodeList[Number(button.dataset.setupConfig)];
    button.onclick = () => showSetupConfig(dialog, node, machine, connections);
  });
  $$("[data-setup-node-path]", root).forEach((button) => {
    const { node, machine } = nodeList[Number(button.dataset.setupNodePath)];
    button.onclick = () => save("nodes", `Edit workspace path for ${node.name}`, `
      ${setupField("Local workspace path on this node", "workspace", { value: node.workspace, required: true })}
      <p class="small muted">Apply the updated config on the node after saving.</p>`, "Save path",
    (values) => ({ ...values, machine_id: machine.id, name: node.name, platform: node.platform }));
  });
  $$("[data-setup-check]", root).forEach((button) => {
    const index = Number(button.dataset.setupCheck);
    const { node, machine } = nodeList[index];
    const targets = [[workspace?.id || "default", workspace?.name || "AIHub workspace"]];
    button.onclick = () => showSetupCheck(dialog, node, targets, checks, (space, result) => {
      const indexOfCheck = checks.findIndex((item) => item.node === node.name && item.space_id === space);
      const record = { ...result, node: node.name, space_id: space };
      if (indexOfCheck < 0) checks.push(record);
      else checks[indexOfCheck] = record;
      if (space === targets[0][0] && setupWorkspaceVerified(record)) loadMachineSetup(root);
    });
  });
}

function setupField(label, name, { value = "", placeholder = "", required = false, hint = "" } = {}) {
  return `<label class="field"><span>${esc(label)}</span><input name="${name}" value="${esc(value)}" placeholder="${esc(placeholder)}"${required ? " required" : ""}>
    ${hint ? `<small class="muted field-hint">${hint}</small>` : ""}</label>`;
}

function setupSelect(label, name, items, selected) {
  return `<label class="field"><span>${esc(label)}</span><select name="${name}">${setupOptions(items, selected)}</select></label>`;
}

function setupDialog(dialog, title, content, submitLabel, submit) {
  dialog.innerHTML = `<form><h3 id="setup-dialog-title">${esc(title)}</h3>${content}
    <div class="setup-error small" role="alert"></div><menu>
      <button class="btn ghost" type="button" data-close-setup>${submit ? "Cancel" : "Close"}</button>
      ${submit ? `<button class="btn primary" type="submit">${esc(submitLabel)}</button>` : ""}</menu></form>`;
  const form = $("form", dialog);
  $("[data-close-setup]", dialog).onclick = () => dialog.close();
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!submit) return;
    const values = Object.fromEntries([...new FormData(form)].map(([key, value]) => [key, value.trim()]));
    const error = $(".setup-error", form);
    const fields = [...form.elements].filter((field) => !field.disabled);
    error.textContent = "";
    fields.forEach((field) => { field.disabled = true; });
    dialog.oncancel = (e) => e.preventDefault();
    try { await submit(values); }
    catch (e) { error.textContent = e.message; }
    finally {
      fields.forEach((field) => { field.disabled = false; });
      dialog.oncancel = null;
    }
  };
  dialog.showModal();
  return form;
}

function showSetupCheck(dialog, node, targets, checks, onCheck) {
  const prior = new Map(checks.filter((result) => result.node === node.name).map((result) => [result.space_id, result]));
  const showResults = (result) => {
    const results = $("#setup-check-results", dialog);
    results.innerHTML = (result?.checks || []).map((item) => {
      const status = { pass: "Passed", fail: "Failed", pending: "Pending" }[item.status] || "Unknown";
      return `<div><strong>${esc(item.name)}</strong> <span class="pill ${item.status === "pass" ? "running" : "attention"}">${status}</span>
        <div class="small">${esc(item.detail)}</div></div>`;
    }).join("");
  };
  const form = setupDialog(dialog, `Check ${node.name}`, `
    ${setupSelect("Shared space", "space_id", targets, targets[0][0])}
    <div class="setup-stack" id="setup-check-results" role="status" aria-live="polite"></div>`, "Check setup", async (values) => {
    $("#setup-check-results", dialog).textContent = "Checking…";
    try {
      const result = await post(`/api/setup/nodes/${encodeURIComponent(node.name)}/check`, values);
      prior.set(values.space_id, result);
      showResults(result);
      onCheck(values.space_id, result);
      refresh().catch(() => {});
    } catch (e) {
      showResults(prior.get(values.space_id));
      throw e;
    }
  });
  const target = form.elements.space_id;
  target.onchange = () => showResults(prior.get(target.value));
  target.onchange();
}

function showSetupConfig(dialog, node, machine, connections) {
  const config = { name: node.name, hub: location.origin, token: "<your AIHub token>", host_id: machine.id, workspace: node.workspace };
  const extra = connections.filter((item) => item.machine_id === machine.id && item.space_id !== "default")
    .map(({ space_id, local_path }) => [space_id, setupMachinePath(machine, node.platform, local_path)]).filter(([, path]) => path);
  const line = ([key, value]) => `${key} = ${JSON.stringify(value)}`;
  const snippet = [...Object.entries(config).map(line),
    ...(extra.length ? ["", "[spaces]", ...extra.map(([id, path]) => line([JSON.stringify(id), path]))] : [])].join("\n");
  const path = node.platform === "windows" ? "%APPDATA%\\aihub\\node.toml" : "~/.config/aihub/node.toml";
  const form = setupDialog(dialog, `Node config for ${node.name}`, `
    <p class="small">Add these settings to <code>${esc(path)}</code>. Fill in the token locally and run <code>aihub node</code>.</p>
    <textarea class="setup-snippet" rows="9" readonly aria-label="Node TOML configuration" spellcheck="false">${esc(snippet)}</textarea>
    <div class="setup-row-actions"><button class="btn ghost sm" id="setup-copy" type="button">Copy TOML</button>
      <span class="small muted" id="setup-copy-result" role="status"></span></div>`);
  $("#setup-copy", form).onclick = async () => {
    const text = $("textarea", form);
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text.value);
      else {
        text.select();
        if (!document.execCommand("copy")) throw new Error("Clipboard unavailable.");
      }
      $("#setup-copy-result", form).textContent = "Copied.";
      $(".setup-error", form).textContent = "";
    } catch {
      text.focus();
      text.select();
      $(".setup-error", form).textContent = "Copy the selected TOML manually.";
    }
  };
}

/* ---------- side panel ---------- */
function moreMenu(items, label = "More actions") {
  return `<details class="more-menu"><summary class="icon-btn" title="${esc(label)}" aria-label="${esc(label)}">${ic("more")}</summary>
    <div class="more-items" role="menu">${items}</div></details>`;
}
document.addEventListener("click", (event) => {
  for (const menu of $$("details.more-menu[open]")) {
    if (!menu.contains(event.target) || event.target.closest(".more-items button, .more-items a")) menu.open = false;
  }
});
function closePanel() {
  ++state.taskPanelEpoch;
  redrawHistoryTranslation = null;
  state.panel = null;
  state.taskId = null;
  const panel = $("#panel");
  panel._fileWatch?.();
  panel.classList.add("hidden");
  panel.classList.remove("task-panel", "task-expanded");
  $$(".tcard.on").forEach((c) => c.classList.remove("on"));
}
function setTaskPanelWidth(panel, toggle) {
  const expanded = state.panel === "task" && state.taskPanelExpanded;
  panel.classList.toggle("task-expanded", expanded);
  if (!toggle) return;
  const label = expanded ? "Restore task detail width" : "Expand task detail";
  toggle.title = label;
  toggle.setAttribute("aria-label", label);
  toggle.setAttribute("aria-expanded", String(expanded));
  toggle.innerHTML = ic(expanded ? "restore" : "expand");
}
function showPanel(html) {
  const panel = $("#panel");
  panel._fileWatch?.();
  panel.innerHTML = html;
  panel.classList.toggle("task-panel", state.panel === "task");
  const toggle = $("#pn-resize", panel);
  setTaskPanelWidth(panel, toggle);
  panel.classList.remove("hidden");
  hydrateIcons(panel);
  $("#pn-x", panel).onclick = closePanel;
  if (toggle) {
    toggle.onpointerdown = (event) => {
      const editing = document.activeElement;
      if (event.button === 0 && panel.contains(editing) && editing.matches("input, textarea, select")) {
        event.preventDefault();
      }
    };
    toggle.onclick = () => {
      state.taskPanelExpanded = !state.taskPanelExpanded;
      setTaskPanelWidth(panel, toggle);
    };
  }
}
const fileParent = rel => rel.split("/").slice(0, -1).join("/");
const filePreviewHash = (path, fragment = "") => "#preview?" + new URLSearchParams({path, fragment});
function openPreviewHash(hash) {
  const params = new URLSearchParams(hash.slice("#preview?".length));
  return openWorkspaceFile(params.get("path") || "", params.get("fragment") || "");
}
document.addEventListener("click", e => {
  // Only live workspace downloads. Artifact revision URLs must stay immutable.
  const download = e.target.closest('a[download][href^="/fs/"]');
  if (download) download.search = freshFileQuery();
  const link = e.target.closest("a[data-workspace-link],a[data-chat-image]");
  if (!link || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (link.hasAttribute("data-chat-image")) {
    const ref = link.getAttribute("href");
    if (ref.startsWith("/api/chat-image?")) openWorkspaceFile(link.title, "", ref);
    return;
  }
  openPreviewHash(link.hash);
});

function previewHtml(text, title) {
  // Keep workspace files out of AIHub's origin, even when the file contains scripts.
  const frame = document.createElement("iframe");
  frame.title = title;
  frame.setAttribute("sandbox", "allow-scripts allow-downloads allow-popups");
  frame.referrerPolicy = "no-referrer";
  const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; " +
    "media-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'";
  frame.srcdoc = '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' +
    policy + '"><meta name="referrer" content="no-referrer">' + text;
  return frame;
}

// A ZIP entry is only a label. Never use its name to open a workspace path.
function showArchive(dlg, archive, name) {
  const {entries, truncated, size} = archive;
  const files = entries.filter(e => !e.dir);
  const count = n => n + (n === 1 ? " file" : " files");
  $(".file-location small", dlg).textContent = "ZIP archive · " + fmtSize(size) + (truncated ? "" : " · " + count(files.length));
  const body = $(".file-content", dlg);
  const first = entries[0]?.path.split("/")[0];
  // Skip the redundant wrapper folder in packages such as foo.zip containing foo/…
  const root = first && first === name.slice(0, -4) && entries.every(e =>
    e.path.startsWith(first + "/") || (e.dir && e.path === first)) ? first + "/" : "";
  let prefix = root;
  body.innerHTML = `<div class="zip-tools">
      <button type="button" class="icon-btn sm" data-up title="Back" aria-label="Back to parent folder">${ic("back")}</button>
      <strong aria-live="polite"></strong>
      <label>${ic("search")}<input type="search" aria-label="Search archive" placeholder="Search files" autocomplete="off" spellcheck="false"></label>
    </div>
    ${truncated ? '<p class="zip-note">Partial listing. Download the ZIP for all files.</p>' : ""}
    <div class="zip-list"></div>`;
  const list = $(".zip-list", body), up = $("[data-up]", body), heading = $("strong", body), search = $("input", body);
  function directory() {
    const folders = new Map(), rows = [];
    for (const entry of entries) {
      if (!entry.path.startsWith(prefix)) continue;
      const tail = entry.path.slice(prefix.length);
      const folder = tail.split("/")[0];
      if (!entry.dir && folder === tail) { rows.push(entry); continue; }
      if (!folders.has(folder)) folders.set(folder, {path: prefix + folder, dir: true, count: 0});
      if (!entry.dir) folders.get(folder).count++;
    }
    const collator = new Intl.Collator(undefined, {numeric:true});
    const byName = (a, b) => collator.compare(a.path, b.path);
    return [...folders.values()].sort(byName).concat(rows.sort(byName));
  }
  function display() {
    const query = search.value.trim().toLowerCase();
    const rows = query ? files.filter(e => e.path.slice(root.length).toLowerCase().includes(query)) : directory();
    up.hidden = !!query || prefix === root;
    heading.textContent = query ? count(rows.length) : prefix === root ? "Contents" : base(prefix);
    heading.title = query ? "" : prefix.slice(0, -1);
    list.innerHTML = rows.map(row => {
      const {dir, path} = row;
      const icon = dir ? "folder" : isImg(path) ? "image" : /\.(patch|diff)$/i.test(path) ? "patchFile"
        : /\.(md|txt|csv)$/i.test(path) ? "textFile" : /\.(json|[jt]sx?|py|css|html?)$/i.test(path) ? "codeFile" : "file";
      const parent = query && fileParent(path.slice(root.length));
      const label = `<span><bdi>${esc(base(path))}</bdi>${parent ? `<small>${esc(parent)}</small>` : ""}</span>`;
      const info = dir ? (truncated ? "" : count(row.count)) : fmtSize(row.size);
      const content = `${ic(icon)}${label}<span class="zip-size">${esc(info)}</span>`;
      return dir ? `<button type="button" class="zip-row" title="${esc(path)}" data-folder="${esc(path)}">${content}${ic("chev")}</button>`
        : `<div class="zip-row" title="${esc(path)}">${content}</div>`;
    }).join("") || `<p class="zip-note">${query ? "No matching files" : "No files to show"}</p>`;
    list.scrollTop = 0;
  }
  list.onclick = event => {
    const folder = event.target.closest("[data-folder]");
    if (!folder) return;
    prefix = folder.dataset.folder + "/";
    display();
    up.focus({preventScroll:true});
  };
  up.onclick = () => {
    const previous = prefix.slice(0, -1);
    prefix = previous.slice(0, previous.lastIndexOf("/") + 1);
    display();
    $$("[data-folder]", list).find(button => button.dataset.folder === previous)?.focus();
  };
  search.oninput = () => {
    // Keep the search field in place when the result list gets shorter.
    list.style.height = search.value && files.length ? (list.style.height || Math.max(128, list.offsetHeight) + "px") : "";
    display();
  };
  display();
}

async function showDownload(dlg, rel, read) {
  const name = base(rel), zip = /\.zip$/i.test(name), folder = fileParent(rel) || "Workspace";
  const url = fsUrl(rel);
  const body = $(".file-content", dlg), location = $(".file-location", dlg);
  dlg.classList.add("file-summary");
  if (!$("footer", dlg)) {
    location.insertAdjacentHTML("beforebegin", zip
      ? `<span class="zip-art" aria-hidden="true">${ic("zipFolder")}${ic("zipFront")}${ic("zipTeeth")}</span>`
      : ic("file", "file-art"));
    $("a[download]", dlg).remove();
    dlg.insertAdjacentHTML("beforeend", `<footer>${ic("folder")}<span title="${esc(folder)}">${esc(folder)}</span>
      <a class="btn primary" href="${esc(url)}" download>${ic("download")}Download${zip ? " ZIP" : ""}</a></footer>`);
  }
  const type = zip ? "ZIP archive" : name.split(".").pop().toUpperCase() + " file";
  $("small", location).textContent = type;
  if (zip) {
    try {
      const archive = await (await read("GET", "/api/fs/archive?path=" + encodeURIComponent(rel))).json();
      if (dlg.open) showArchive(dlg, archive, name);
      return;
    } catch (error) {
      if (error.status !== 400) throw error;
      body.textContent = "The contents of this ZIP can’t be listed. Download it to inspect the archive.";
    }
  }
  const response = await read("HEAD");
  const bytes = response.headers.get("content-length");
  if (bytes != null) $("small", location).textContent = type + " · " + fmtSize(Number(bytes));
  if (!zip) {
    body.textContent = "Download this file to open it on your device.";
    if (/^(application\/pdf|audio\/|video\/)/i.test(response.headers.get("content-type") || "")) {
      body.innerHTML = `<a class="btn ghost sm" href="${esc(freshFileUrl(rel))}" target="_blank" rel="noopener">Open file ${ic("expand")}</a>`;
    }
  }
}

function trackFileButton(rel) {
  if (!state.tracking || !/^(?:projects\/[^/]+|artifacts)\/.+/.test(rel) || rel.includes("/tasks/")) return "";
  return `<button class="icon-btn sm" type="button" data-track-file title="Track in Artifacts" aria-label="Track in Artifacts">${ic("cube")}</button>`;
}

function bindTrackFile(container, rel) {
  const button = $("[data-track-file]", container);
  if (button) button.onclick = () => openTrackArtifact(rel);
}

const refreshFileButton = `<button class="icon-btn sm" type="button" data-file-refresh title="Reload current file" aria-label="Reload current file">${ic("refreshUsage")}</button>`;

// Workspace paths refer to the current file, independently of chat events and artifact snapshots.
function watchCurrentFile(host, body, rel, render, imageUrl = "") {
  const controller = new AbortController(), {signal} = controller;
  const refresh = $("[data-file-refresh]", host);
  let version = null, retry = false, busy = false, queued = false;
  const active = () => !signal.aborted && host.isConnected && (!host.matches("dialog") || host.open);
  const stamp = res => res.headers.get("X-AIHub-File-Version");

  async function request(method, url = imageUrl || freshFileUrl(rel)) {
    const res = await fetch(url, {method, cache:"no-store", signal});
    if (res.status === 401) showLogin();
    if (!res.ok) throw Object.assign(new Error(), {status:res.status});
    return res;
  }
  function available(ok) {
    const link = $("a[download], a[data-unavailable]", host);
    if (link) {
      link.toggleAttribute("download", ok);
      link.toggleAttribute("data-unavailable", !ok);
      link.classList.toggle("hidden", !ok);
    }
    for (const el of $$("[data-track-file], #pv-edit, footer", host)) el.classList.toggle("hidden", !ok);
  }
  async function load(force = false) {
    if (!active()) return;
    if (!force && (document.hidden || (!version && !retry))) return;
    if (busy) { if (force) queued = true; return; }
    busy = true;
    try {
      let head;
      if (!force) {
        head = await request("HEAD");
        if (!active() || (!retry && stamp(head) === version)) return;
      }
      refresh.disabled = true;
      const top = body.scrollTop, left = body.scrollLeft;
      if (!$("footer", host)) host.classList.remove("file-summary");
      await render(async (method = "GET", url) => {
        const res = method === "HEAD" && head ? head : await request(method, url);
        version = stamp(res);
        return res;
      });
      if (!active()) return;
      if (!retry && (top || left)) body.scrollTo(left, top);
      retry = false;
      available(true);
    } catch (error) {
      if (!active()) return;
      retry = error.status === 404 || !error.status || error.status >= 500;
      version = null;
      host._drawing?.dispose();
      body.classList.remove("drawing");
      $("[data-source]", host)?.classList.add("hidden");
      if (host.matches("dialog")) host.classList.add("file-summary");
      available(false);
      body.textContent = error.status === 404 ? "File not found: " + rel : "Unable to open this file. Check its path and access.";
    } finally {
      busy = false;
      refresh.disabled = false;
      if (queued) { queued = false; load(true); }
    }
  }
  refresh.onclick = () => load(true);
  const check = () => load();
  const timer = setInterval(check, 2000);
  document.addEventListener("visibilitychange", check, {signal});
  window.addEventListener("focus", check, {signal});
  host._fileWatch = () => {
    clearInterval(timer);
    controller.abort();
    delete host._fileWatch;
  };
  return load(true);
}

async function previewImage(body, rel, read, imageUrl = "") {
  await read("HEAD");
  const img = new Image();
  img.alt = base(rel);
  img.onerror = () => {
    if (img.parentNode === body) body.textContent = "Image unavailable in this workspace.";
  };
  img.src = imageUrl ? imageUrl + "&read=" + ++fileReadId : freshFileUrl(rel);
  body.replaceChildren(img);
}

const isPreviewText = rel => /\.(?:md|markdown|txt|jsonl?|py|[jt]sx?|toml|ya?ml|sh|log|csv|html?|css|rs|go|c|h|java|rb|xml|sql|ini|conf)$/i.test(rel);

async function openWorkspaceFile(rel, fragment = "", imageUrl = "") {
  if (!rel || /[\\\x00-\x1f]/.test(rel) || rel.split("/").some(p => !p || p.startsWith("."))) {
    toast("Choose a file inside the shared workspace.", true);
    return;
  }
  const url = imageUrl || fsUrl(rel), name = base(rel);
  const dlg = document.createElement("dialog");
  dlg.className = "file-preview";
  dlg.setAttribute("aria-label", name);
  dlg.innerHTML = `<div class="pn-h"><div class="file-location" tabindex="-1" autofocus><b title="${esc(name)}">${esc(name)}</b><small class="muted" title="${esc(rel)}">${imageUrl ? "Gemini" : esc(fileParent(rel) || "Workspace")}</small></div>
    ${imageUrl ? "" : trackFileButton(rel)}${refreshFileButton}
    <button class="btn ghost sm hidden" type="button" data-source>Source</button>
    <a class="icon-btn sm" target="_blank" rel="noopener" title="Open in new tab" aria-label="Open in new tab" href="${esc(imageUrl || filePreviewHash(rel,fragment))}">${ic("expand")}</a>
    <a class="icon-btn sm" href="${esc(url)}" download="${esc(name)}" title="Download" aria-label="Download">${ic("download")}</a>
    <button class="icon-btn sm" type="button" data-close title="Close" aria-label="Close">${ic("x")}</button></div>
    <div class="file-content"><p class="muted">Opening file…</p></div>`;
  const body = $(".file-content", dlg);
  $("[data-close]", dlg).onclick = () => dlg.close();
  dlg.onclose = () => {
    dlg._fileWatch?.();
    dlg._drawing?.dispose();
    dlg.remove();
  };
  document.body.append(dlg);
  dlg.showModal();
  if (imageUrl) return watchCurrentFile(dlg, body, rel, read => previewImage(body, rel, read, imageUrl), imageUrl);
  bindTrackFile(dlg, rel);
  return watchCurrentFile(dlg, body, rel, async read => {
    if (/\.excalidraw$/i.test(rel)) return previewDrawing(dlg, await read());
    if (isImg(rel)) return previewImage(body, rel, read);
    if (!isPreviewText(rel)) {
      if (!name.includes(".")) {
        const list = await api("/api/fs?path=" + encodeURIComponent(rel), {cache:"no-store"});
        body.innerHTML = list.items.map(item => `<a class="fs-row" data-workspace-link href="${esc(filePreviewHash(rel + "/" + item.name))}">${ic(item.dir ? "folder" : "file")}${esc(item.name)}</a>`).join("") || "<p>Empty folder</p>";
        $("a[download]", dlg)?.remove();
        $("[data-track-file]", dlg)?.remove();
      } else {
        await showDownload(dlg, rel, read);
      }
      return;
    }
    const source = await (await read()).text();
    if (!dlg.open) return;
    const raw = document.createElement("pre");
    raw.className = "raw";
    raw.textContent = source;
    if (/\.html?$/i.test(rel)) {
      const frame = previewHtml(source, name);
      const toggle = $("[data-source]", dlg);
      toggle.classList.remove("hidden");
      frame.hidden = toggle.textContent === "Preview";
      raw.hidden = !frame.hidden;
      body.replaceChildren(frame, raw);
      toggle.onclick = () => {
        frame.hidden = !frame.hidden;
        raw.hidden = !frame.hidden;
        toggle.textContent = frame.hidden ? "Preview" : "Source";
      };
    } else if (/\.(md|markdown)$/i.test(rel)) {
      body.innerHTML = '<article class="md">' + md(source.replace(/^---[\s\S]*?\n---\n/, ""), fileParent(rel)) + '</article>';
      if (fragment) {
        const slug = s => s.trim().toLowerCase().replace(/[^\p{L}\p{N}_\s-]/gu, "").replace(/\s+/g, "-");
        $$("h1,h2,h3,h4", body).find(h => slug(h.textContent) === slug(fragment))?.scrollIntoView();
      }
    } else body.replaceChildren(raw);
  });
}

async function previewFile(rel) {
  if (/\.(?:html?|zip|excalidraw)$/i.test(rel)) return openWorkspaceFile(rel);
  state.panel = "file"; state.taskId = null; $$(".tcard.on").forEach((c) => c.classList.remove("on"));
  const name = base(rel), url = fsUrl(rel), editable = /\.(md|txt)$/i.test(rel);
  showPanel(`<div class="pn-h">${ic(isImg(rel) ? "image" : "file")}<b title="${esc(rel)}">${esc(name)}</b>
    ${trackFileButton(rel)}${refreshFileButton}${editable ? `<button class="icon-btn sm" id="pv-edit" title="Edit">${ic("edit")}</button>` : ""}<a class="icon-btn sm" href="${esc(url)}" download title="Download">${ic("download")}</a><button class="icon-btn sm" id="pn-x">${ic("x")}</button></div>
    <div class="pv-body"><div class="muted small" style="margin-bottom:10px">${esc(rel)}</div><div data-live-content>Opening file…</div></div>`);
  const panel = $("#panel"), body = $("[data-live-content]", panel);
  bindTrackFile(panel, rel);
  if (editable) $("#pv-edit").onclick = () => openEditor(rel);
  return watchCurrentFile(panel, body, rel, async read => {
    if (isImg(rel)) return previewImage(body, rel, read);
    if (isPreviewText(rel)) {
      const source = await (await read()).text();
      body.innerHTML = /\.(md|markdown)$/i.test(rel)
        ? '<div class="md">' + md(source.replace(/^---[\s\S]*?\n---\n/, ""), fileParent(rel)) + '</div>'
        : '<pre class="raw">' + esc(source) + '</pre>';
    } else {
      await read("HEAD");
      body.textContent = "No preview for this file type.";
    }
  });
}

/* ---------- task detail ---------- */
function fitTaskTitle() {
  const title = state.panel === "task" && $("#t-title");
  if (!title) return;
  title.style.height = "auto";
  title.style.height = title.scrollHeight + "px";
}
new ResizeObserver(fitTaskTitle).observe($("#panel"));

function openTask(id) { ++state.taskPanelEpoch; state.panel = "task"; state.taskId = id; state.editingDesc = false; renderTaskPanel(); $$(".tcard").forEach((c) => c.classList.toggle("on", c.dataset.task === id)); }
async function patchTask(id, data) {
  try {
    const t = await send("PATCH", `/api/tasks/${encodeURIComponent(id)}`, data);
    applyTaskUpdate(t);
    return t;
  } catch (e) { toast(e.message, true); }
}
function applyTaskUpdate(task) {
  const index = state.tasks.findIndex((t) => t.id === task.id);
  if (index >= 0) state.tasks[index] = { ...state.tasks[index], ...task };
  renderChrome();
  if (!state.route.startsWith("s/") && !ASYNC_PAGES.includes(state.route.split("/")[0])) renderView(true);
  if (state.panel === "task" && state.taskId === task.id) renderTaskPanel();
}
function humanActionBanner(t) {
  const action = t.human_action;
  const uncertain = t.phase === "continuation_uncertain";
  const pending = state.humanActionRequests.has(t.id);
  const title = uncertain ? (action?.source === "submission" ? "Submission unconfirmed" : "Continuation unconfirmed")
    : action?.kind === "administrator" ? "Administrator action required" : "Waiting for you";
  const button = uncertain ? (pending ? "Checking…" : "Check original session")
    : (pending ? "Continuing…" : "I've completed this");
  return `<div class="banner warn">${ic(uncertain ? "alert" : "user")}<div class="human-action">
    <b>${title}</b>
    ${action?.node && action?.session ? `<dl>
      <dt>Machine</dt><dd>${esc(action.node)}</dd>
      <dt>Action</dt><dd>${esc(action.action)}</dd>
      <dt>Check</dt><dd>${esc(action.verify)}</dd>
    </dl>` : "<p>The original session details are unavailable.</p>"}
    ${uncertain ? `<p class="human-action-note">${esc(t.result_note || "Check the original session for the agent’s result.")}</p>` : ""}
    <div class="human-action-controls">
      ${action?.node && action?.session ? `<a class="btn ghost sm" href="${sessHash(action.node, action.session)}">Open original session</a>` : ""}
      ${action?.id && action.node && action.session && (uncertain || (action.action && action.verify))
        ? `<button type="button" class="btn primary sm" id="t-human-action" ${pending ? "disabled" : ""}>${button}</button>` : ""}
    </div>
  </div></div>`;
}
async function handleHumanAction(t) {
  const current = state.tasks.find((task) => task.id === t.id);
  const actionId = t.human_action?.id;
  if (!actionId || current?.phase !== t.phase || current.human_action?.id !== actionId
      || state.humanActionRequests.has(t.id)) return;

  const check = t.phase === "continuation_uncertain";
  state.humanActionRequests.add(t.id);
  renderTaskPanel();
  try {
    const updated = await post(`/api/tasks/${encodeURIComponent(t.id)}/${check ? "check-continuation" : "resume"}`,
      { action_id: actionId });
    const index = state.tasks.findIndex((task) => task.id === t.id);
    if (updated.id === t.id && index >= 0) state.tasks[index] = updated;
    if (updated.phase === "continuation_uncertain") {
      toast(updated.result_note || "The original session has no confirmed result yet.", true);
    } else {
      toast(check ? `Checked the original session for ${t.id}.` : `Confirmation sent for ${t.id}.`);
    }
  } catch (error) {
    const fallback = check ? "Could not check the original session."
      : "Could not confirm continuation. Check the original session.";
    toast(error.status && error.message ? error.message : fallback, true);
  } finally {
    await refresh().catch(() => {});
    state.humanActionRequests.delete(t.id);
    if (state.panel === "task" && state.taskId === t.id) renderTaskPanel();
  }
}
function taskBanner(t) {
  if (isHumanPause(t)) return humanActionBanner(t);
  const source = acceptanceSourceLabel(t);
  const who = t.assignee ? `${agentInfo(t.assignee).label}${t.assignee_node ? " on " + t.assignee_node : ""}` : "the agent";
  if (t.phase === "submitting") return `<div class="banner run">${ic("send2")}<div><b>Submitting to ${esc(who)}</b>Confirming the message was sent.</div></div>`;
  if (t.phase === "running") return `<div class="banner run">${ic("bolt")}<div><b>Running on ${esc(who)}</b>Waiting for its result (done, blocked or failed).</div></div>`;
  const load = t.conversation_load;
  if (t.phase === "loading_chat") return `<div class="banner run">${ic("terminal")}<div><b>${esc(chatLoadText(load))}</b>
    ${load && chatLoadPending(load) ? '<button type="button" class="btn ghost sm" id="t-cancel-chat">Stop waiting</button>' : ""}</div></div>`;
  if (t.phase === "verifying") return `<div class="banner run">${ic("check")}<div><b>Verifying independently</b>Checking the acceptance criteria.</div></div>`;
  if (["failed", "unknown"].includes(load?.state)) {
    return `<div class="banner warn">${ic("alert")}<div><b>${esc(chatLoadText(load))}</b></div></div>`;
  }
  if (t.status === "review" && t.verified)
    return `<div class="banner warn">${ic("alert")}<div><b>Needs review</b>${esc(t.result_note || t.verified)}</div></div>`;
  if (t.status !== "done" && t.result === "blocked") return `<div class="banner bad">${ic("alert")}<div><b>Previous run blocked</b>${esc(t.result_note || "no reason given")}</div></div>`;
  if (t.status !== "done" && ((t.acceptance || []).some((a) => a.state === "fail") || t.result === "failed")) {
    const failedCheck = t.acceptance_source === "self" ? "Self-check found unmet criteria" : "Verification failed after the previous run";
    const title = t.result === "done" ? failedCheck : t.result === "failed" ? "Failed" : "Not met";
    return `<div class="banner bad">${ic("x")}<div><b>${title}</b>${esc(t.result_note || "")}</div></div>`;
  }
  if (t.status === "done" && (t.verified || source) && (t.acceptance || []).length && t.acceptance.every((a) => a.state === "pass"))
    return `<div class="banner ok">${ic("check")}<div><b>${source || "Verified done"}</b>${esc(t.verified)}</div></div>`;
  if (t.status === "done") return `<div class="banner warn">${ic("alert")}<div><b>Marked done, not verified</b>Choose Verify independently to check the acceptance criteria.</div></div>`;
  if (t.verified) return `<div class="banner warn">${ic("alert")}<div><b>Needs review</b>${esc(t.verified)} — some criteria could not be checked.</div></div>`;
  return "";
}
const desktopReopenKey = (session) => JSON.stringify([session.node, session.id]);
function reopenWindowsChat(session) {
  return post(`/api/nodes/${encodeURIComponent(session.node)}/sessions/${encodeURIComponent(session.id)}/open-bound-chat`,
    {conversation_id: session.conversation_id});
}
async function reopenTaskDesktopChat(t, session) {
  const key = desktopReopenKey(session);
  if (state.desktopReopens.has(key)) return;
  const isOpen = () => state.panel === "task" && state.taskId === t.id;
  state.desktopReopens.add(key);
  if (isOpen()) renderTaskPanel();
  try {
    const result = await reopenWindowsChat(session);
    toast(result.detail, result.status !== "ready");
  } catch (error) {
    toast(error.message, true);
  } finally {
    state.desktopReopens.delete(key);
    if (isOpen()) {
      renderTaskPanel();
      $("#t-reopen-chat")?.focus({preventScroll: true});
    }
  }
}
const taskGroups = new Map();
const taskGroupPath = (id, action) => `/api/tasks/${encodeURIComponent(id)}/${action}`;
const taskGroupCurrent = (id) => state.panel === "task" && state.taskId === id && $("#t-quick-chat");
const taskGroupRefKey = (ref) => JSON.stringify([ref.participant, ref.index, ref.digest]);
const chatRequestId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
const taskGroupDraftKey = (id, target) => `aihub.task-draft:${JSON.stringify([id, target])}`;
const TASK_GROUP_STATE = {...STATE_LABEL, offline: "Offline", unavailable: "Unavailable", changed: "Chat changed", reserved: "Reserved by another task"};
const followupCli = (s) => s?.kind === "tmux" && ["codex", "agy", "claude"].includes(s.agent);
// References stay bound to the one ordinary Mac terminal that requested them.
function originalSession(target, isolated = false) {
  if (isolated || !followupCli(target) || target.node !== "mac" || target.isolation_id
      || !state.nodes.some(n => n.name === "mac" && n.original_files === true)) return "";
  const session = target.session || target.id;
  return session?.startsWith("tmux:") ? session : "";
}
const originalPickerHint = "Attach originals from this Mac · Option-click to upload a copy";
const originalRecipientHint = "These originals belong to another chat. Switch back or remove them.";
class LocalOriginal {
  constructor(ref, session, source = null) {
    if (!ref || !/^local-[0-9a-f]{32}$/.test(ref.id) || typeof ref.name !== "string" || !ref.name
        || typeof ref.path !== "string" || !ref.path.startsWith("/") || !Number.isSafeInteger(ref.size)
        || ref.size < 0 || (source && (source.size !== ref.size || source.name.normalize() !== ref.name.normalize())))
      throw new Error("Could not verify the selected file.");
    Object.assign(this, {name: ref.name, size: ref.size, path: ref.path, id: ref.id, session, source});
  }
}
const originalMismatch = (files, session) => files.some(f => f instanceof LocalOriginal && f.session !== session);
const pendingOriginals = new WeakMap();
const selectingOriginals = input => pendingOriginals.get(input)?.current() || false;

// Read only the current event. Browsers often hide the full path, especially for screenshots.
function localHints(files, transfer) {
  let uriList = "";
  try { uriList = transfer.getData?.("text/uri-list") || ""; } catch { /* Protected clipboard format. */ }
  const urls = uriList.split(/\r?\n/).filter(line => line && !line.startsWith("#"));
  const hints = new Map();
  files.forEach((file, i) => {
    let path = file.path;
    if (!path && urls.length === files.length) {
      try {
        const url = new URL(urls[i]);
        if (url.protocol === "file:" && !url.host && !url.search && !url.hash) path = decodeURIComponent(url.pathname);
      } catch { /* The browser upload remains available. */ }
    }
    if (typeof path !== "string" || !/^\/[^/]/.test(path) || /[\x00-\x1f\x7f]/.test(path)
        || path.split("/").pop().normalize() !== file.name.normalize()) return;
    hints.set(i, {path, name: file.name, size: file.size, lastModified: file.lastModified});
  });
  return hints;
}

// Both composers use a native picker, or try to match explicit paths from a paste or drop.
// The opaque IDs use the ordinary send protocol. Original files never enter the upload queue.
async function selectAttachments(scope, transfer = null) {
  if (!scope?.session || !scope.current()) return;
  const {input, session} = scope;
  if (selectingOriginals(input)) return toast("Finish choosing the current files first.");
  const files = transfer && [...transfer.files];
  const hints = files && localHints(files, transfer);
  if (files && !hints.size) return scope.add(files);
  pendingOriginals.set(input, scope);
  scope.render();
  const active = () => pendingOriginals.get(input) === scope && scope.current();
  let selected;
  try {
    const result = files ? await post("/api/local-files/match", {session, files: [...hints.values()]})
      : await post("/api/local-files/pick", {session});
    if (!active()) return;
    if (!Array.isArray(result?.files) || (files && result.files.length !== hints.size))
      throw new Error("Could not verify the selected files.");
    if (files) {
      selected = [...files];
      let index = 0;
      for (const i of hints.keys()) {
        const ref = result.files[index++];
        if (ref) selected[i] = new LocalOriginal(ref, session, files[i]);
      }
    } else {
      selected = result.files.map(ref => new LocalOriginal(ref, session));
    }
  } catch (error) {
    if (!active()) return;
    if (files) selected = files;
    else showAttachmentChoices(scope, error.message);
  } finally {
    if (pendingOriginals.get(input) === scope) {
      pendingOriginals.delete(input);
      if (scope.current()) scope.render();
    }
  }
  if (selected?.length && scope.current()) scope.add(selected);
}

function followupAttachments(target, isolated) {
  if (!followupCli(target)) return "";
  const node = state.nodes.find(n => n.name === target.node);
  if (!isolated && !target.isolation_id && node?.file_followups === true) return "files";
  return node?.image_followups === true ? "images" : "";
}
const isolatedFileHint = "Ask Claude to request the file, then share it through Review files.";
const isolatedImageNotice = "Claude receives the original image via this session’s private read_file tool. The filename is hidden from Claude. The upload stays in the shared inbox.";
function followupIssue(text, references, target, files = [], isolated = false) {
  if (references) return "Remove references to send while working.";
  if (/^[!/]/.test(text.trimStart())) return "Wait for the agent to finish before sending commands.";
  if (!files.length) return "";
  const attachments = followupAttachments(target, isolated);
  if (!attachments) return "This agent only accepts text while working.";
  if (files.some(file => file.workspacePath)) return "Choose files from this device while working.";
  if (attachments === "images" && files.some(file => !isDesktopImage(file)))
    return isolated ? isolatedFileHint : "Choose a local PNG, JPEG, WebP, or GIF image.";
  if (files.some(file => isDesktopImage(file) && file.type && !/^image\/(png|jpeg|webp|gif)$/i.test(file.type)))
    return "Choose a local PNG, JPEG, WebP, or GIF image.";
  if (isolated && files.some(file => file.size > 4 * 1024 * 1024))
    return "Each image for isolated Claude must be 4 MiB or smaller.";
  return "";
}
function followupReceipt(mode, result, agent) {
  if (agent === "agy") {
    if (result.delivery === "queued")
      return mode === "steer" ? "Gemini queued this message for the next turn." : "Queued in Gemini for the next turn.";
    if (result.delivery === "accepted") return "Gemini cleared the input. Chat entry not yet confirmed.";
    if (result.delivery === "recorded")
      return mode === "steer" ? "Recorded in Gemini. Guidance may take effect after this step." : "Message recorded in Gemini.";
  }
  if (agent === "claude") return "Guidance sent to Claude’s queue.";
  return mode === "queue" ? "Sent to the CLI queue." : "Guidance sent to the CLI.";
}

// Keep the mode with its draft through short reservations and approval prompts.
// A changed roster must never turn a correction into an ordinary new request.
const followupDraftModes = new Map();
function followupNotice(id) {
  return `<div id="${id}-note" class="task-group-tools hidden">
    <span class="small muted grow" role="status"></span>
    <button type="button" class="btn soft xs hidden">Use new message</button>
  </div>`;
}
function followupChoice(picker, target, modes, hasDraft, idle, disabled) {
  const current = target && picker.dataset.target === target ? picker.value : "";
  if (!hasDraft) followupDraftModes.delete(target);
  const wanted = current || followupDraftModes.get(target);
  const held = Boolean(target && hasDraft && wanted && !modes.includes(wanted));
  const selected = held || modes.includes(wanted) ? wanted : modes[0] || "";
  if (hasDraft && target && selected) followupDraftModes.set(target, selected);
  picker.dataset.target = modes.length ? target : "";
  picker.toggleAttribute("data-held", held);
  const note = $("#" + picker.id + "-note");
  note.classList.toggle("hidden", !held);
  if (held) {
    const button = $("button", note);
    const choice = selected === "queue" ? "Queued draft" : "Guidance draft";
    $("span", note).textContent = idle ? choice + " saved. The agent is now idle."
      : modes.length ? "Queue unavailable. Choose Steer to guide this turn." : choice + " saved. Sending is temporarily unavailable.";
    button.classList.toggle("hidden", !idle);
    button.disabled = disabled;
    button.onclick = () => {
      followupDraftModes.delete(target);
      picker.dataset.target = "";
      picker.dispatchEvent(new Event("change"));
    };
  }
  return {selected, held};
}
function followupRow(id) {
  return `<div class="task-group-tools hidden">
    <select id="${id}" aria-label="Message delivery" style="flex: none"></select>
    <span class="small muted grow"></span>
  </div>${followupNotice(id)}`;
}
function renderFollowup(picker, source, target, disabled, issue, hasDraft, idle) {
  const modes = ["steer", "queue"].filter(mode => source?.state === "busy" && Array.isArray(source.followups)
    && source.followups.includes(mode));
  picker.parentElement.classList.toggle("hidden", !modes.length);
  const {selected, held} = followupChoice(picker, target, modes, hasDraft, idle, disabled);
  if (!modes.length) return "";
  const claude = (source.agent || source.session?.agent) === "claude";
  const options = (held ? `<option value="${selected}" disabled>${selected === "queue" ? "Queue" : "Steer"}</option>` : "")
    + modes.map(mode => `<option value="${mode}">${claude ? "Queue guidance" : mode === "queue" ? "Queue" : "Steer"}</option>`).join("");
  renderTaskMemberOptions(picker, options, selected);
  picker.disabled = disabled || (!held && modes.length === 1);
  picker.nextElementSibling.textContent = issue || (claude ? "Claude reads guidance after the current step." : selected === "queue" ? "Send after this turn." : "Guide this turn. May wait for the current step.");
  return held ? "" : selected;
}
const chosenFollowup = (picker) => picker.parentElement.classList.contains("hidden") ? "" : picker.value;
function taskGroupRecord(id) {
  if (!taskGroups.has(id)) {
    let target = "";
    try { target = sessionStorage.getItem(taskGroupDraftKey(id, "")) || ""; } catch {}
    taskGroups.set(id, {target, drafts: new Map(), participants: null, loading: null, revision: 0, error: "", sending: false, recovering: false});
  }
  return taskGroups.get(id);
}
function taskGroupDraft(id, group, target = group.target) {
  if (!group.drafts.has(target)) {
    let draft;
    try { draft = JSON.parse(sessionStorage.getItem(taskGroupDraftKey(id, target))); } catch {}
    group.drafts.set(target, {text: draft?.text || "", refs: draft?.refs || [], held: draft?.held === true,
      quickContext: draft?.quickContext === true, composerContext: draft?.composerContext === true,
      requestId: draft?.requestId || "", notice: "", error: false});
  }
  return group.drafts.get(target);
}
function saveTaskGroupDraft(id, target, draft) {
  try {
    const key = taskGroupDraftKey(id, target);
    if (draft.text || draft.refs.length || draft.held || draft.quickContext || draft.composerContext)
      sessionStorage.setItem(key, JSON.stringify({text: draft.text, refs: draft.refs, held: draft.held,
        requestId: draft.requestId, quickContext: draft.quickContext, composerContext: draft.composerContext}));
    else sessionStorage.removeItem(key);
  } catch {}
}
function selectTaskGroupChat(id, group, target) {
  if (group.target !== target) group.selectionRevision = (group.selectionRevision || 0) + 1;
  group.target = target;
  try { sessionStorage.setItem(taskGroupDraftKey(id, ""), target); } catch {}
}
function taskGroupParticipant(group) {
  return group.participants?.find((participant) => participant.id === group.target);
}
function setTaskGroupParticipants(id, group, participants, preferred = group.target) {
  if (!Array.isArray(participants)) throw new Error("Could not read task chats.");
  group.participants = participants;
  const target = participants.find((participant) => participant.id === preferred) || participants[0];
  selectTaskGroupChat(id, group, target?.id || "");
}
function renderTaskReferenceChips(element, refs, disabled) {
  const html = refs.map((item, index) => `<button type="button" class="tag task-group-ref" data-tq-remove="${index}" title="${esc(item.excerpt)}"
    aria-label="${esc(`Remove reply from ${item.label}`)}" ${disabled ? "disabled" : ""}><span>${esc(item.label)} · ${esc(item.excerpt)}</span>${ic("x")}</button>`).join("");
  if (element.innerHTML !== html) element.innerHTML = html;
  element.classList.toggle("hidden", !refs.length);
}
function taskMemberOption(member, disabled = false) {
  const label = [memberDisplay(member), member.isolation_id && "Isolated", member.node, TASK_GROUP_STATE[member.state]].filter(Boolean).join(" · ");
  return `<option value="${esc(member.id)}" ${disabled ? "disabled" : ""}>${esc(label)}</option>`;
}
function renderTaskMemberOptions(picker, options, selected) {
  if (picker.dataset.options !== options) {
    picker.innerHTML = options;
    picker.dataset.options = options;
  }
  if (picker.value !== selected) picker.value = selected;
}
function taskGroupMarkup() {
  return `<form id="t-quick-chat" class="task-group" aria-label="Task chat">
    <div class="task-group-tools">
      <select id="tq-target" aria-label="Send to agent chat" disabled><option>Loading chats…</option></select>
      <button type="button" id="tq-add" class="btn ghost sm">${ic("plus")}Add agent</button>
      <button type="button" id="tq-search" class="btn ghost sm">${ic("search")}Search replies</button>
    </div>
    <div id="tq-refs" class="task-group-refs hidden" aria-label="Selected reply references"></div>
    ${followupRow("tq-followup")}
    <div class="task-group-send">
      <input type="text" id="tq-message" aria-label="Message the selected agent" placeholder="Message the selected agent…" autocomplete="off" enterkeyhint="send" disabled>
      <button type="submit" id="tq-send" class="btn primary sm" disabled>${ic("send2")}Send</button>
    </div>
    <label class="task-context-option" title="Adds the task ID and a short instruction for searching linked chats.">
      <input type="checkbox" id="tq-context" aria-description="Adds the task ID and a short instruction for searching linked chats." disabled>Include MCP search hint
    </label>
    <div class="task-group-meta hidden"><span id="tq-status" class="muted small" role="status"></span><a id="tq-open" class="btn ghost xs hidden">Open chat</a>
      <button type="button" id="tq-recover" class="btn ghost xs hidden">I checked the chat</button></div>
  </form>`;
}
function renderTaskGroup(id, group = taskGroupRecord(id)) {
  if (!taskGroupCurrent(id)) return;
  const selected = taskGroupParticipant(group);
  const targets = $("#tq-target"), input = $("#tq-message"), draft = taskGroupDraft(id, group);
  $("#tq-summary").textContent = group.sending ? "Sending…" : draft.held || draft.error ? "Check delivery"
    : draft.text || draft.refs.length ? "Draft" : "";
  if (!$("#t-quick").open) return;
  const options = group.participants?.length ? group.participants.map((participant) => taskMemberOption(participant)).join("")
    : `<option value="">${group.loading ? "Loading chats…" : "Choose an agent chat"}</option>`;
  renderTaskMemberOptions(targets, options, group.target);
  const changing = group.sending || group.recovering;
  targets.disabled = changing || !group.participants?.length;
  $("#tq-add").disabled = changing || group.participants === null;
  const online = selected && !["offline", "unavailable", "changed"].includes(selected.state);
  const delivery = selected?.delivery, unknown = draft.held || delivery?.state === "unknown";
  const issue = followupIssue(draft.text, draft.refs.length);
  const picker = $("#tq-followup");
  const mode = renderFollowup(picker, followupCli(selected) ? selected : null, selected && "quick:" + id + ":" + selected.id,
    changing || Boolean(group.translating || delivery) || unknown, issue, Boolean(draft.text), selected?.state === "idle");
  const blocked = picker.hasAttribute("data-held") || selected &&
    (["starting", "attention", "reserved"].includes(selected.state) || (selected.state === "busy" && !mode));
  $("#tq-search").disabled = changing || !selected || !!selected.isolation_id || group.participants.length < 2 || Boolean(mode);
  const context = $("#tq-context");
  context.checked = draft.quickContext;
  context.parentElement.classList.toggle("hidden", Boolean(mode || selected?.isolation_id));
  context.disabled = !selected || changing || Boolean(group.translating || delivery) || unknown;
  if (input.value !== draft.text) input.value = draft.text;
  input.disabled = !selected;
  input.readOnly = group.sending;
  const send = $("#tq-send");
  send.innerHTML = ic("send2") + (mode === "steer" ? "Steer" : mode === "queue" ? "Queue" : "Send");
  send.disabled = !online || blocked || changing || Boolean(group.translating) || Boolean(delivery) || unknown
    || !draft.text.trim() || Boolean(mode && (issue || group.error));
  const recoverable = unknown && online && delivery?.state !== "pending";
  $("#tq-recover").classList.toggle("hidden", !recoverable);
  $("#tq-recover").disabled = changing;
  renderTaskReferenceChips($("#tq-refs"), draft.refs, group.sending);
  const status = $("#tq-status");
  const hint = group.translating && group.translating === group.target ? "Translating message…"
    : group.sending || delivery?.state === "pending" ? "Sending…" : group.recovering ? "Clearing the send lock…"
    : unknown ? draft.notice || "Delivery unconfirmed. Check the selected chat before sending again."
    : draft.notice || group.error || (blocked || (selected && !online) ? TASK_GROUP_STATE[selected.state]
      : !group.loading && !selected ? "Add an online agent chat to send a message." : "");
  if (status.textContent !== hint) status.textContent = hint;
  status.classList.toggle("task-group-error", Boolean(unknown || draft.error || group.error));
  const link = $("#tq-open"), linked = Boolean(online && selected.node && selected.session);
  link.classList.toggle("hidden", !linked);
  link.parentElement.classList.toggle("hidden", !hint && !linked && !recoverable);
  if (linked) link.href = sessHash(selected.node, selected.session, id, selected.id);
}
function loadTaskGroup(id) {
  const group = taskGroupRecord(id);
  if (group.loading) return group.loading;
  const revision = group.revision;
  group.loading = api(taskGroupPath(id, "chats")).then((data) => {
    if (revision !== group.revision) return;
    setTaskGroupParticipants(id, group, data.participants);
    if (state.sessionTaskId === id) {
      group.flowData = {collaboration:data.collaboration,discussion:data.discussion};
      state.taskTimeline?.flow?.receive(group.flowData);
    }
    group.error = "";
  }).catch((error) => { if (revision === group.revision) group.error = error.message; }).finally(() => {
    group.loading = null;
    renderTaskGroup(id, group);
    if (state.sessionTaskId === id && state.cur && revision === group.revision && !group.error) {
      if (state.taskTimeline?.taskId === id) {
        if (state.taskTimeline.hash !== location.hash) return;
        const member = resolveTaskMember(group.participants, state.cur.node, state.cur.id, state.sessionTaskMemberId);
        if (!member) return returnToTask(id);
        if (taskMemberHistoryOnly(member)) return location.replace(taskPageHash(id));
        if (!taskMemberMatches(member, state.cur)) chooseTaskRecipient(member, true);
        else {
          state.taskTimeline.history.setParticipants(group.participants);
          renderDesktopComposer();
        }
      } else if (taskChatChanged()) returnToTask(id);
      else renderDesktopComposer();
    }
    if (revision !== group.revision && (taskGroupCurrent(id) || state.sessionTaskId === id)) loadTaskGroup(id);
  });
  return group.loading;
}
function bindTaskGroup(t) {
  const form = $("#t-quick-chat");
  if (!form) return;
  const id = t.id, group = taskGroupRecord(id);
  $("#tq-followup").onchange = () => renderTaskGroup(id, group);
  $("#tq-target").onchange = (event) => {
    selectTaskGroupChat(id, group, event.target.value);
    renderTaskGroup(id, group);
  };
  $("#tq-message").oninput = (event) => {
    const draft = taskGroupDraft(id, group);
    draft.text = event.target.value;
    draft.revision = (draft.revision || 0) + 1;
    if (!draft.held) { draft.notice = ""; draft.error = false; }
    saveTaskGroupDraft(id, group.target, draft);
    renderTaskGroup(id, group);
  };
  $("#tq-context").onchange = (event) => {
    const draft = taskGroupDraft(id, group);
    draft.quickContext = event.target.checked;
    saveTaskGroupDraft(id, group.target, draft);
  };
  $("#tq-refs").onclick = (event) => {
    const button = event.target.closest("[data-tq-remove]");
    if (!button || group.sending) return;
    const draft = taskGroupDraft(id, group);
    draft.refs.splice(Number(button.dataset.tqRemove), 1);
    saveTaskGroupDraft(id, group.target, draft);
    renderTaskGroup(id, group);
    $("#tq-search").focus();
  };
  $("#tq-add").onclick = () => openTaskGroupAgents(id, group);
  $("#tq-search").onclick = () => openTaskGroupReferences(id, group);
  $("#tq-recover").onclick = () => acknowledgeTaskGroupDelivery(id, group);
  $("#tq-message").onkeydown = (event) => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat && !$("#tq-send").disabled) form.requestSubmit($("#tq-send"));
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if ($("#tq-send").disabled || group.sending) return;
    const target = group.target, draft = taskGroupDraft(id, group);
    const mode = chosenFollowup($("#tq-followup"));
    const text = draft.text, references = draft.refs.map((item) => item.ref), includeContext = draft.quickContext;
    let outgoing = text, retryKey = null;
    const participant = taskGroupParticipant(group), key = taskGroupTranslationKey(participant);
    if (translationEnabled() && key && hasHanText(text)) {
      const panelEpoch = state.taskPanelEpoch, selection = group.selectionRevision, draftRevision = draft.revision, generation = translationGeneration;
      const session = state.sessions.find((item) => item.node === participant.node && item.id === participant.session);
      retryKey = desktopTranslationAttemptKey(session, [id, target], generation, draftRevision, text, references, includeContext);
      const cached = retryKey && draft.retryTranslation?.key === retryKey ? draft.retryTranslation.text : undefined;
      group.translating = target;
      renderTaskGroup(id, group);
      try {
        outgoing = await translateOutgoingText(text, generation, cached);
      } catch (error) {
        draft.notice = "Translation failed. " + error.message;
        draft.error = true;
        return;
      } finally {
        group.translating = "";
        renderTaskGroup(id, group);
      }
      if (outgoing === null || generation !== translationGeneration || panelEpoch !== state.taskPanelEpoch || !taskGroupCurrent(id)
          || selection !== group.selectionRevision || group.target !== target
          || draftRevision !== draft.revision || text !== draft.text || JSON.stringify(references) !== JSON.stringify(draft.refs.map((item) => item.ref))
          || includeContext !== draft.quickContext || taskGroupTranslationKey(taskGroupParticipant(group)) !== key
          || $("#tq-send").disabled) return;
      if (/[\r\n]/.test(outgoing)) {
        draft.notice = "The translation contains more than one line. Edit the draft and try again.";
        draft.error = true;
        renderTaskGroup(id, group);
        return;
      }
    }
    if (mode !== chosenFollowup($("#tq-followup"))) return;
    if (taskGroupParticipant(group)?.isolation_id && (references.length || includeContext))
      return toast("Remove references before sending to an isolated agent.", true);
    const issue = mode && followupIssue(outgoing, references.length);
    if (issue) return toast(issue, true);
    const requestId = chatRequestId();
    group.sending = true;
    draft.held = true;
    draft.requestId = requestId;
    draft.retryTranslation = null;
    saveTaskGroupDraft(id, target, draft);
    renderTaskGroup(id, group);
    try {
      const result = await post(taskGroupPath(id, "chat-message"), {
        participant: target, text: outgoing, request_id: requestId,
        ...(mode ? {followup: mode} : {references, include_task_context: includeContext}),
      });
      if (result.ok !== true || (mode && result.followup !== mode)) throw new Error("Could not confirm that the message was sent.");
      Object.assign(draft, {text: "", refs: [], held: false, requestId: "", quickContext: false,
        notice: mode ? followupReceipt(mode, result, participant.agent) : "Sent.", error: false});
    } catch (error) {
      draft.held = error.delivery !== "not_attempted";
      if (!draft.held) {
        draft.requestId = "";
        if (retryKey) draft.retryTranslation = {key: retryKey, text: outgoing};
      }
      draft.notice = error.message;
      draft.error = true;
    } finally {
      ++group.revision;
      group.sending = false;
      saveTaskGroupDraft(id, target, draft);
      renderTaskGroup(id, group);
      loadTaskGroup(id);
    }
  };
  const quick = $("#t-quick");
  quick.ontoggle = () => {
    if (!quick.isConnected || !quick.open) return;
    renderTaskGroup(id, group);
    loadTaskGroup(id);
  };
  renderTaskGroup(id, group);
}
async function acknowledgeTaskGroupDelivery(id, group) {
  const participant = taskGroupParticipant(group), draft = taskGroupDraft(id, group);
  if (!participant || group.recovering || group.sending || participant.delivery?.state === "pending"
      || !confirm("Have you checked what arrived in the original agent chat? This clears the send lock.")) return;
  const expected = draft.requestId || participant.delivery?.attempt_id;
  group.recovering = true;
  ++group.revision;
  renderTaskGroup(id, group);
  try {
    const {participants} = await api(taskGroupPath(id, "chats"));
    const current = participants.find((item) => item.id === participant.id);
    if (!current || ["offline", "unavailable", "changed", "reserved"].includes(current.state))
      throw new Error("Could not verify the original agent chat.");
    setTaskGroupParticipants(id, group, participants, participant.id);
    let notice = "Send unlocked.";
    if (current.delivery) {
      if (current.delivery.state !== "unknown" || !current.delivery.attempt_id)
        throw new Error("The previous message is still being handled.");
      if (current.delivery.attempt_id === expected) {
        const result = await post(taskGroupPath(id, "chat-message/acknowledge"), {participant: current.id, attempt_id: expected});
        if (result.ok !== true) throw new Error("Could not confirm that the send lock was cleared.");
        setTaskGroupParticipants(id, group, result.participants, participant.id);
      } else notice = "A different send still needs review in the original agent chat.";
    }
    Object.assign(draft, {held: false, requestId: "", notice, error: false});
    saveTaskGroupDraft(id, participant.id, draft);
  } catch (error) {
    draft.notice = error.message;
    draft.error = true;
  } finally {
    ++group.revision;
    group.recovering = false;
    renderTaskGroup(id, group);
    loadTaskGroup(id);
  }
}

function renderTaskPanel() {
  const t = state.tasks.find((x) => x.id === state.taskId);
  if (!t) return closePanel();
  const previous = $("#panel [data-panel-task]");
  const same = previous?.dataset.panelTask === t.id && previous.dataset.epoch === String(state.taskPanelEpoch);
  const scroll = same ? $("#panel").scrollTop : 0;
  const expanded = id => same && $(id, previous)?.open ? "open" : "";
  const metadata = [t.priority === "high" ? "High priority" : t.priority === "low" ? "Low priority" : "",
    t.due && `Due ${t.due}`, t.tags.length && `${t.tags.length} tag${t.tags.length === 1 ? "" : "s"}`].filter(Boolean).join(" · ");
  const done = t.checklist.filter((c) => c.done).length, n = t.checklist.length, pct = n ? Math.round(done / n * 100) : 0;
  const acceptance = t.acceptance || [], source = acceptanceSourceLabel(t);
  const passed = acceptance.filter((criterion) => criterion.state === "pass").length;
  const hist = state.handoffs.filter((h) => h.task === t.id);
  const sess = t.assignee_session && state.sessions.find((s) => s.id === t.assignee_session && s.node === t.assignee_node);
  const sessionName = t.assignee_title || sess?.name || t.assignee || t.assignee_session || "Choose chat…";
  const sessionHint = t.assignee_conversation
    ? [agentInfo(t.assignee).label, "tmux", t.assignee_node, sess ? STATE_LABEL[sessState(sess)] : "Saved chat"].filter(Boolean).join(" · ")
    : sess ? sessionSubtitle(sess) : [t.assignee_node, t.assignee_session && "Unavailable"].filter(Boolean).join(" · ");
  const resuming = t.phase === "loading_chat" || state.conversationResumes.has(t.id);
  const canReopen = sess?.kind === "gui" && sess.desktop_reopen === true && typeof sess.conversation_id === "string" && sess.conversation_id;
  const reopening = canReopen && state.desktopReopens.has(desktopReopenKey(sess));
  const unavailable = Boolean(t.phase || resuming || reopening);
  const hasRun = t.result || t.activity.some((a) => a.kind === "event" && a.text.startsWith("Running on "));
  const feed = t.activity.filter((a) => state.ptab === "comments" ? a.kind === "comment" : a.kind !== "comment").slice().reverse();
  showPanel(`<div class="pn-h">${ic("tasks")}<b>Task Detail</b>
    <button type="button" class="icon-btn sm" id="pn-resize" aria-controls="panel"></button>
    <button type="button" class="icon-btn sm" id="pn-x" aria-label="Close task detail">${ic("x")}</button></div>
  <div class="pn-b" data-panel-task="${esc(t.id)}" data-epoch="${state.taskPanelEpoch}">
    <div><textarea class="pn-title" id="t-title" rows="1">${esc(t.title)}</textarea>
      <div class="pn-row" style="margin-top:8px"><span class="idchip">#${esc(t.id)}</span>
      <select class="stsel ${t.status}" id="t-status">${STATUS.map(([k, l]) => `<option value="${k}" ${k === t.status ? "selected" : ""}>${l}</option>`).join("")}</select>
      <select class="stsel" id="t-proj" title="Project — moves the task file" style="background-color:var(--bg-2)">${[["", "General"], ...state.projects.map((p) => [p.slug, p.title])].map(([v, l]) => `<option value="${esc(v)}" ${v === (t.project || "") ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div></div>
    ${taskBanner(t)}
    <div class="pn-sec"><h4>Description</h4>${state.editingDesc ? `<textarea class="desc-ed" id="t-desc">${esc(t.description)}</textarea>`
      : `<div class="desc" id="t-desc-v">${t.description ? `<div class="md">${md(t.description, taskFileDir(t))}</div>` : `<span class="muted">Add a description…</span>`}</div>`}</div>
    ${t.status === "in_progress" && t.review_feedback ? `<div class="pn-sec" id="t-review-feedback"><h4>Changes requested</h4><div class="review-feedback">${esc(t.review_feedback)}</div></div>` : ""}
    <div class="pn-sec"><h4>Done when <span class="muted">(${passed}/${acceptance.length} ${source ? "passed · " + source : "verified"})</span></h4>
      <div class="acc">${acceptance.map((a, i) => {
        const status = a.state === "pass" ? "Passed" : a.state === "fail" ? "Failed" : "Not checked yet";
        const evidence = typeof a.evidence === "string" && a.evidence.trim() ? `<small class="muted acc-evidence">${esc(a.evidence)}</small>` : "";
        return `<div class="cli ${a.state}"><span class="mk" title="${esc(a.state && source ? status + " · " + source : status)}">${a.state === "pass" ? ic("check") : a.state === "fail" ? ic("x") : ""}</span>
          <div class="acc-copy"><span>${esc(a.text)}</span>${evidence}</div><button class="icon-btn" data-rmacc="${i}" title="Remove">${ic("x")}</button></div>`;
      }).join("")}</div>
      <div class="cladd">${ic("plus")}<input id="t-newacc" placeholder="Add an outcome"></div>
      <div class="hint2">Describe the results you need. The agent chooses how to achieve them.</div></div>
    <div class="pn-sec"><h4>Checklist <span class="muted">(${done}/${n})</span></h4>
      ${n ? `<div class="prog"><div class="bar"><span style="width:${pct}%"></span></div><b>${pct}%</b></div>` : ""}
      <div class="cl">${t.checklist.map((c, i) => `<div class="cli ${c.done ? "done" : ""}"><button class="chk ${c.done ? "on" : ""}" data-ck="${i}">${ic("check")}</button><span>${esc(c.text)}</span><button class="icon-btn" data-rmck="${i}" title="Remove">${ic("x")}</button></div>`).join("")}</div>
      <div class="cladd">${ic("plus")}<input id="t-newck" placeholder="Add an item"></div></div>
    <div class="task-extras">
      <details id="t-properties" ${expanded("#t-properties")}>
        <summary>${ic("settings")}Task properties<small>${esc(metadata)}</small>${ic("down")}</summary>
        <div class="task-fields">
          <div class="props">
            <div class="prop"><span>Chat</span><button type="button" class="pbtn" id="t-assign" aria-label="Choose task chat" title="${esc(sessionHint || "Choose task chat")}" ${unavailable ? "disabled" : ""}>${sess || t.assignee ? avatar(sess || t.assignee, "xs") : ic("user")}<span>${esc(sessionName)}</span>${ic("down")}</button></div>
            <div class="prop"><span>Priority</span><select id="t-prio">${["low", "medium", "high"].map((p) => `<option value="${p}" ${p === t.priority ? "selected" : ""}>${p[0].toUpperCase() + p.slice(1)}</option>`).join("")}</select></div>
            <div class="prop"><span>Due date</span><input type="date" id="t-due" value="${esc(t.due)}"></div>
          </div>
          <div class="pn-sec"><span class="lbl2">Tags</span><div class="tags">${t.tags.map((g, i) => `<span class="tag">${esc(g)}<button data-rmtag="${i}" aria-label="Remove">${ic("x")}</button></span>`).join("")}<button class="tagadd" id="t-addtag">+ Add tag</button></div></div>
        </div>
      </details>
      ${t.status === "in_progress" ? `<details id="t-quick" ${expanded("#t-quick")}>
        <summary>${ic("chat")}Quick message<small id="tq-summary"></small>${ic("down")}</summary>
        ${taskGroupMarkup()}
      </details>` : ""}
    </div>
    ${hist.length ? `<div class="pn-sec"><h4>Handoff notes</h4><div class="hist">${hist.map((h) => `<div class="hi" data-preview="${esc(h.rel)}" style="cursor:pointer"><span class="pair">${avatar(h.from, "sm")}${ic("right", "arrow")}${avatar(h.to, "sm")}</span>
      <div class="txt"><div><b>${esc(agentInfo(h.from).label)} → ${esc(agentInfo(h.to).label)}</b></div><small>${esc(h.note || h.title || "")}</small></div><span class="t">${ago(h.mtime, " ago")}</span></div>`).join("")
      }</div></div>` : ""}
    <div class="pn-foot">${sess && t.status === "in_progress" ? `<a class="btn soft sm" id="t-open-chat" href="${sessHash(sess.node, sess.id, t.id)}">${ic("chat")}Open task chat</a>`
      : sess && !isHumanPause(t) ? `<a class="btn soft sm" href="${sessHash(sess.node, sess.id)}">${avatar(sess, "xs")} Open ${esc(sessionName)}</a>` : ""}
      ${canReopen ? `<button type="button" class="btn ghost sm" id="t-reopen-chat" ${reopening || (t.phase && !isHumanPause(t)) ? "disabled" : ""}>${ic("restore")}${reopening ? "Reopening…" : "Reopen on Windows"}</button>` : ""}
      <button class="btn ${t.status === "in_progress" ? "ghost" : "primary"} sm" id="t-assign2" ${unavailable ? "disabled" : ""}>${ic("send2")}${resuming ? "Opening chat…" : t.status === "in_progress" ? "Task brief" : t.assignee_conversation && !sess ? "Resume &amp; preview" : hasRun ? "Run again" : "Run on agent"}</button>
      <button class="btn ghost sm" id="t-verify" title="A fresh agent checks every outcome independently" ${unavailable ? "disabled" : ""}>${ic("check")}Verify</button>
      <span class="grow"></span>
      ${moreMenu(`${["review", "done"].includes(t.status) && !unavailable ? `<button type="button" id="t-request-changes">${ic("edit")}Request changes</button>` : ""}
        <button type="button" id="t-file">${ic("file")}Open task file</button>
        <button type="button" class="danger" id="t-del">${ic("trash")}Delete task</button>`, "More task actions")}</div>
    <div class="pn-sec"><div class="ptabs2"><button data-pt="comments" class="${state.ptab === "comments" ? "on" : ""}">${ic("chat")}Comments</button><button data-pt="activity" class="${state.ptab === "activity" ? "on" : ""}">${ic("clock")}Activity</button></div>
      <div class="feed">${feed.map((a) => `<div class="fi ${esc(a.kind)}">${a.kind === "comment" ? `<span class="avatar xs" style="--c:#2563eb">${ic("user")}</span>` : `<span class="dotx"></span>`}<div class="txt">${a.kind === "comment" ? "" : `<b>${esc(a.kind)}</b> `}${esc(a.text)}<small>${esc(a.ts)}</small></div></div>`).join("")
        || `<span class="muted small">${state.ptab === "comments" ? "No comments yet." : "No activity yet."}</span>`}</div>
      ${state.ptab === "comments" ? `<div class="cbox"><input id="t-comment" placeholder="Add a comment…"><button class="icon-btn sm" id="t-csend">${ic("send2")}</button></div>` : ""}</div>
  </div>`);
  $("#panel").scrollTop = scroll;
  const ta = $("#t-title"); fitTaskTitle();
  bindTaskGroup(t);
  ta.oninput = fitTaskTitle; ta.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); ta.blur(); } };
  ta.onblur = () => { if (ta.value.trim() && ta.value.trim() !== t.title) patchTask(t.id, { title: ta.value.trim() }); };
  $("#t-status").onchange = (e) => patchTask(t.id, { status: e.target.value });
  $("#t-prio").onchange = (e) => patchTask(t.id, { priority: e.target.value });
  $("#t-proj").onchange = (e) => patchTask(t.id, { project: e.target.value }).then((x) => x && toast(`Moved to ${projTitle(x.project)} · ${x.rel}`));
  $("#t-due").onchange = (e) => patchTask(t.id, { due: e.target.value });
  $("#t-assign").onclick = () => openTaskSession(t);
  $("#t-assign2").onclick = () => t.assignee_conversation ? openConversationRun(t) : openAssign(t);
  const reopen = $("#t-reopen-chat");
  if (reopen) reopen.onclick = () => reopenTaskDesktopChat(t, sess);
  const stopWaiting = $("#t-cancel-chat");
  if (stopWaiting) stopWaiting.onclick = async () => {
    stopWaiting.disabled = true;
    try { applyTaskUpdate(await cancelTaskChat(t.id, t.conversation_load.id)); }
    catch (error) { toast(error.message, true); stopWaiting.disabled = false; }
  };
  if ($("#t-request-changes")) $("#t-request-changes").onclick = () => openRequestChanges(t);
  const humanActionButton = $("#t-human-action");
  if (humanActionButton) humanActionButton.onclick = () => handleHumanAction(t);
  $("#t-file").onclick = () => previewFile(t.rel);
  $("#t-verify").onclick = async () => {
    try { await post(`/api/tasks/${encodeURIComponent(t.id)}/verify`, {}); toast(`Verifying ${t.id} independently…`); await refresh(); } catch (e) { toast(e.message, true); }
  };
  $$("#panel [data-rmacc]").forEach((b) => (b.onclick = () => patchTask(t.id, { acceptance: t.acceptance.filter((_, i) => i !== +b.dataset.rmacc) })));
  $("#t-newacc").onkeydown = (e) => { if (e.key === "Enter" && e.target.value.trim()) patchTask(t.id, { acceptance: [...(t.acceptance || []), { text: e.target.value.trim(), state: "" }] }).then(() => $("#t-newacc")?.focus()); };
  $$("#panel [data-rmtag]").forEach((b) => (b.onclick = () => patchTask(t.id, { tags: t.tags.filter((_, i) => i !== +b.dataset.rmtag) })));
  $("#t-addtag").onclick = (e) => {
    const inp = document.createElement("input"); inp.className = "taginput"; inp.placeholder = "Tag"; e.currentTarget.replaceWith(inp); inp.focus();
    const commit = () => { const v = inp.value.trim(); if (v && !t.tags.includes(v)) patchTask(t.id, { tags: [...t.tags, v] }); else renderTaskPanel(); };
    inp.onkeydown = (ev) => { if (ev.key === "Enter") inp.blur(); if (ev.key === "Escape") { inp.value = ""; inp.blur(); } }; inp.onblur = commit;
  };
  if (state.editingDesc) { const d = $("#t-desc"); d.focus(); d.onblur = () => { state.editingDesc = false; if (d.value !== t.description) patchTask(t.id, { description: d.value }); else renderTaskPanel(); }; }
  else $("#t-desc-v").onclick = (e) => { if (e.target.closest("a")) return; state.editingDesc = true; renderTaskPanel(); };
  $$("#panel [data-ck]").forEach((b) => (b.onclick = () => patchTask(t.id, { checklist: t.checklist.map((c, i) => i === +b.dataset.ck ? { ...c, done: !c.done } : c) })));
  $$("#panel [data-rmck]").forEach((b) => (b.onclick = () => patchTask(t.id, { checklist: t.checklist.filter((_, i) => i !== +b.dataset.rmck) })));
  $("#t-newck").onkeydown = (e) => { if (e.key === "Enter" && e.target.value.trim()) patchTask(t.id, { checklist: [...t.checklist, { text: e.target.value.trim(), done: false }] }).then(() => $("#t-newck")?.focus()); };
  $$("#panel [data-pt]").forEach((b) => (b.onclick = () => { state.ptab = b.dataset.pt; renderTaskPanel(); }));
  $$("#panel [data-preview]").forEach((el) => (el.onclick = () => previewFile(el.dataset.preview)));
  const cs = () => { const v = $("#t-comment").value.trim(); if (v) patchTask(t.id, { comment: v }); };
  if ($("#t-csend")) { $("#t-csend").onclick = cs; $("#t-comment").onkeydown = (e) => { if (e.key === "Enter") cs(); }; }
  $("#t-del").onclick = async () => {
    if (!confirm(`Delete ${t.id} “${t.title}”? This removes tasks/${t.id}.md.`)) return;
    try { await send("DELETE", `/api/tasks/${encodeURIComponent(t.id)}`, {}); closePanel(); toast("Task deleted"); refresh(); } catch (e) { toast(e.message, true); }
  };
}

/* ---------- dialogs ---------- */
const taskGroupAgentDialog = $("#dlg-task-group-agent");
const taskGroupRefDialog = $("#dlg-task-group-refs");
let taskGroupAgentChoice = null, taskGroupRefChoice = null;

function renderTaskGroupAgents() {
  const choice = taskGroupAgentChoice;
  if (!choice) return;
  const options = $("#tqa-options"), query = $("#tqa-filter").value.trim().toLowerCase();
  const linked = (choice.group.participants || []).map((participant) => ({node: participant.node, id: participant.session}));
  const candidates = agentsRunning().filter((s) => ((s.kind === "tmux" && CLI_CHATS.has(s.agent))
    || (s.kind === "gui" && s.native_chat && s.conversation_id))
    && !s.isolation_id && !linked.some((participant) => sameS(participant, s)));
  const entries = candidates.map((s) => {
    const option = sessionChoice(s), waiting = waitingForChat(s);
    return {...option, sub: waiting ? option.sub + " · Waiting for a verified chat" : option.sub,
      value: JSON.stringify([s.node, s.id]), disabled: choice.pending || waiting};
  });
  const visible = entries.filter((entry) => !query || (entry.label + " " + entry.sub).toLowerCase().includes(query));
  const pick = (value) => {
    choice.target = value;
    $("#tqa-save").disabled = false;
    $("#tqa-status").textContent = "";
  };
  choices(options, visible, choice.target, pick);
  $("#tqa-save").disabled = choice.pending || !visible.some((item) => item.value === choice.target && !item.disabled);
  $("#tqa-filter").disabled = choice.pending;
  $("#tqa-cancel").disabled = choice.pending;
  if (!choice.pending && !visible.length) $("#tqa-status").textContent = candidates.length ? "No online chats match." : "All available chats are already linked.";
  else if (!choice.pending && visible.every((item) => item.disabled)) $("#tqa-status").textContent = "Start or resume a conversation in an agent before linking its chat.";
}
function openTaskGroupAgents(id, group, sessionHash = "") {
  taskGroupAgentChoice = {id, group, sessionHash, target: "", pending: false};
  $("#tqa-filter").value = "";
  $("#tqa-status").textContent = "";
  renderTaskGroupAgents();
  taskGroupAgentDialog.showModal();
  const choice = taskGroupAgentChoice;
  refresh().then(() => {
    if (taskGroupAgentDialog.open && taskGroupAgentChoice === choice) renderTaskGroupAgents();
  }).catch(() => {});
}
$("#tqa-filter").oninput = renderTaskGroupAgents;
taskGroupAgentDialog.oncancel = (event) => { if (taskGroupAgentChoice?.pending) event.preventDefault(); };
taskGroupAgentDialog.querySelector("form").onsubmit = async (event) => {
  if (event.submitter?.value === "cancel") return;
  event.preventDefault();
  const choice = taskGroupAgentChoice;
  if (!choice?.target || choice.pending || $("#tqa-save").disabled) return;
  choice.pending = true;
  $("#tqa-status").textContent = "Linking chat…";
  renderTaskGroupAgents();
  try {
    const [node, session] = JSON.parse(choice.target);
    const result = await post(taskGroupPath(choice.id, "chats"), {node, session});
    ++choice.group.revision;
    setTaskGroupParticipants(choice.id, choice.group, result.participants, result.participant.id);
    choice.group.error = "";
    renderTaskGroup(choice.id, choice.group);
    taskGroupAgentDialog.close();
    if (choice.sessionHash && location.hash === choice.sessionHash && sessionTask()?.id === choice.id) {
      chooseTaskRecipient(result.participant);
    }
    if (taskGroupCurrent(choice.id)) $("#tq-message").focus();
  } catch (error) {
    $("#tqa-status").textContent = error.message;
  } finally {
    choice.pending = false;
    if (taskGroupAgentDialog.open) renderTaskGroupAgents();
  }
};

function renderTaskGroupReferences(choice) {
  const results = $("#tqr-results");
  const draft = taskGroupDraft(choice.id, choice.group, choice.target);
  const selected = new Set(draft.refs.map((item) => taskGroupRefKey(item.ref)));
  results.innerHTML = choice.results.map((result, index) => {
    const attached = selected.has(taskGroupRefKey(result.ref));
    return `<button type="button" class="choice task-group-result ${attached ? "on" : ""}" data-tqr-ref="${index}" aria-pressed="${attached}">
      <span class="txt"><b>${esc(result.source.label)}</b><small>${esc(result.excerpt)}</small></span>${ic(attached ? "check" : "plus")}</button>`;
  }).join("");
}
async function searchTaskGroupReferences(choice) {
  clearTimeout(choice.timer);
  choice.request?.abort();
  const request = new AbortController();
  choice.request = request;
  const q = $("#tqr-filter").value.trim();
  choice.results = [];
  renderTaskGroupReferences(choice);
  $("#tqr-status").textContent = q ? "Searching linked replies…" : "Enter keywords to search linked replies.";
  if (!q) return;
  try {
    const params = new URLSearchParams({q, participant: choice.target});
    const data = await api(taskGroupPath(choice.id, "chat-context") + "?" + params, {signal: request.signal});
    if (choice !== taskGroupRefChoice || !taskGroupRefDialog.open || request.signal.aborted || !choice.current()) return;
    choice.results = data.results || [];
    choice.maxReferences = data.limits?.references;
    renderTaskGroupReferences(choice);
    const missing = (data.unavailable || []).map((source) => source.label).filter(Boolean);
    $("#tqr-status").textContent = [choice.results.length ? "" : "No matching replies.", missing.length ? "Unavailable: " + missing.join(", ") : ""].filter(Boolean).join(" ");
  } catch (error) {
    if (choice === taskGroupRefChoice && taskGroupRefDialog.open && !request.signal.aborted && choice.current()) $("#tqr-status").textContent = error.message;
  }
}
function openTaskGroupReferences(id, group, target = group.target, current = () => group.target === target && taskGroupCurrent(id)) {
  clearTimeout(taskGroupRefChoice?.timer);
  taskGroupRefChoice?.request?.abort();
  taskGroupRefChoice = {id, group, target, current, results: [], request: null, timer: null};
  $("#tqr-filter").value = "";
  taskGroupRefDialog.showModal();
  searchTaskGroupReferences(taskGroupRefChoice);
}
$("#tqr-filter").oninput = () => {
  const choice = taskGroupRefChoice;
  if (!choice) return;
  clearTimeout(choice.timer);
  choice.request?.abort();
  choice.results = [];
  renderTaskGroupReferences(choice);
  $("#tqr-status").textContent = "Searching linked replies…";
  choice.timer = setTimeout(() => searchTaskGroupReferences(choice), 180);
};
$("#tqr-filter").onkeydown = (event) => {
  if (event.key !== "Enter" || event.isComposing || event.keyCode === 229 || !taskGroupRefChoice) return;
  event.preventDefault();
  searchTaskGroupReferences(taskGroupRefChoice);
};
$("#tqr-results").onclick = (event) => {
  const button = event.target.closest("[data-tqr-ref]"), choice = taskGroupRefChoice;
  if (!button || !choice || !choice.current()) return;
  const result = choice.results[Number(button.dataset.tqrRef)];
  if (!result) return;
  const draft = taskGroupDraft(choice.id, choice.group, choice.target);
  const key = taskGroupRefKey(result.ref), index = draft.refs.findIndex((item) => taskGroupRefKey(item.ref) === key);
  if (index < 0 && draft.refs.length >= choice.maxReferences) {
    $("#tqr-status").textContent = `Choose up to ${choice.maxReferences} replies.`;
    return;
  }
  if (index >= 0) draft.refs.splice(index, 1);
  else draft.refs.push({ref: result.ref, label: result.source.label, excerpt: result.excerpt});
  saveTaskGroupDraft(choice.id, choice.target, draft);
  renderTaskGroupReferences(choice);
  $(`#tqr-results [data-tqr-ref="${button.dataset.tqrRef}"]`)?.focus();
  renderTaskGroup(choice.id, choice.group);
  renderSessionTaskAgents();
};
taskGroupRefDialog.onclose = () => {
  if (taskGroupRefDialog.open) return;
  clearTimeout(taskGroupRefChoice?.timer);
  taskGroupRefChoice?.request?.abort();
  taskGroupRefChoice = null;
};

function choices(el, items, selected, onPick) {
  el.innerHTML = items.map((it, index) => `${it.group && it.group !== items[index - 1]?.group ? `<div class="choice-group">${esc(it.group)}</div>` : ""}
    <button type="button" class="choice ${it.value === selected ? "on" : ""}" data-v="${esc(it.value)}" aria-pressed="${it.value === selected}" ${it.disabled ? "disabled" : ""}>${it.icon || ""}
    <span class="txt">${esc(it.label)}${it.sub ? `<small>${esc(it.sub)}</small>` : ""}</span></button>`).join("") || `<span class="muted small">Nothing available</span>`;
  el.dataset.v = selected ?? "";
  el.onclick = (e) => {
    const button = e.target.closest(".choice:not(:disabled)");
    if (!button) return;
    el.dataset.v = button.dataset.v;
    $$(".choice", el).forEach((choice) => {
      choice.classList.toggle("on", choice === button);
      choice.setAttribute("aria-pressed", String(choice === button));
    });
    onPick?.(button.dataset.v);
  };
}
const nodeChoice = (n) => ({ value: n.name, label: n.name, sub: osName(n.os), icon: `<span class="avatar sm" style="--c:var(--accent)">${ic(osIcon(n.os))}</span>` });
const joinPath = (n, rel) => n.workspace ? n.workspace.replace(/[\\/]+$/, "") + (n.os === "windows" ? "\\" + rel.replace(/\//g, "\\") : "/" + rel) : "";

function sessionsForProject(project) {
  const tasks = new Set(state.tasks.filter(t => t.project === project.slug).map(t => t.id));
  return agentsRunning().filter((session) => {
    const ids = runningTasks(session);
    if (ids.length) return ids.some(id => tasks.has(id));
    const node = state.nodes.find((n) => n.name === session.node);
    if (!session.cwd || !node?.workspace) return false;
    const normalized = (path) => {
      const slashes = path.replace(/\\/g, "/").replace(/\/+$/, "");
      return node.os === "windows" ? slashes.toLowerCase() : slashes;
    };
    const path = normalized(session.cwd), folder = normalized(joinPath(node, project.rel));
    return path === folder || path.startsWith(folder + "/");
  });
}

const sessionNodes = (project = false) => state.nodes.filter((n) => n.tmux && n.presets.length && (!project || n.workspace));
function nodeOptions(node, preset) { return state.nodes.find((n) => n.name === node)?.agent_options?.[preset]; }
// Keep open forms intact on unrelated hub changes. Detached rows release their listeners automatically.
const modelMenus = new WeakMap();
function watchModelOptions(row, node, preset, update, request = true) {
  const machine = state.nodes.find(n => n.name === node);
  const initial = nodeOptions(node, preset);
  const agent = initial?.agent || preset;
  let last = JSON.stringify(initial);
  const active = () => row.isConnected && modelMenus.get(row) === sync
    && row.closest("dialog[open], .tp-member[open]") && !row.closest("[data-pane].hidden");
  const sync = () => {
    if (!active()) return;
    const opts = nodeOptions(node, preset);
    const next = JSON.stringify(opts);
    if (!opts || next === last) return;
    last = next;
    update(opts);
  };
  modelMenus.set(row, sync);
  $("[data-model-stale]", row)?.remove();
  if (!request || !row.isConnected || !preset || machine?.model_refresh !== true || !CLI_CHATS.has(agent)) return;
  // Only opening or switching the form probes the CLI. The normal hub poll just reconciles its cache.
  const stale = () => {
    if (!active()) return;
    const note = document.createElement("small");
    note.dataset.modelStale = "";
    note.setAttribute("role", "status");
    note.className = "muted";
    note.textContent = agent === "agy" && !nodeOptions(node, preset)?.models?.length
      ? "Couldn’t load models. You can still use the default."
      : "Couldn’t refresh models. Showing saved choices.";
    ($(".tp-field", row) || row).append(note);
    row.classList.remove("hidden");
  };
  post(`/api/nodes/${encodeURIComponent(node)}/agent-options/${encodeURIComponent(preset)}/refresh`, {}).then(result => {
    if (!active()) return;
    const opts = result?.options;
    if (result?.stale || !Array.isArray(opts?.models) || (opts.agent && opts.agent !== agent)) return stale();
    // Keep last tied to /nodes. A poll that began before this request may still carry the old catalog.
    if (JSON.stringify(opts) !== last || result.raw_options) update(opts, result.raw_options);
  }, stale);
}
// The switch shows the effective value. Keep the override separate so an inherited
// preference follows future changes, including when the CLI defaults to Fast.
function bindFastMode(row, opts, current, setup) {
  let box = $(".fast-mode", row);
  if (opts.agent !== "codex" || !Array.isArray(opts.fast_models)) {
    box?.remove();
    return;
  }
  if (!box) {
    box = document.createElement("div");
    box.className = "fast-mode";
    box.innerHTML = `<label><input type="checkbox" role="switch" aria-label="Fast mode">
      <span>Fast <small class="muted"></small><small class="muted fast-hint"></small></span></label>
      <button type="button" class="fast-reset">Use default</button>`;
    row.append(box);
  }
  const toggle = $("input", box), reset = $("button", box);
  if (current) toggle.dataset.override = String(current.fast ?? "");
  const update = () => {
    const value = toggle.dataset.override, inherit = !value;
    const fallback = setup ? opts.cli_default_fast ?? opts.default_fast : opts.default_fast;
    toggle.checked = !toggle.disabled && (inherit ? fallback : value === "true");
    const source = setup ? "CLI default" : "default";
    $("small", box).textContent = toggle.disabled ? "" :
      `· ${toggle.checked ? "On" : "Off"}${inherit ? " (" + source + ")" : ""}`;
    $(".fast-hint", box).textContent = toggle.disabled ? "Unavailable for this model" : "Faster replies may use more quota.";
    reset.classList.toggle("hidden", toggle.disabled || inherit);
    reset.title = `Use ${source} (${fallback ? "on" : "off"})`;
  };
  toggle.onchange = () => { toggle.dataset.override = String(toggle.checked); update(); };
  reset.onclick = () => {
    toggle.dataset.override = "";
    update();
    toggle.focus();
    box.dispatchEvent(new Event("change", {bubbles: true}));
  };
  return (model) => {
    toggle.disabled = !opts.fast_models.includes(model);
    update();
  };
}
function fastOption(row) {
  const toggle = $(".fast-mode input", row);
  if (!toggle) return {};
  return { fast: toggle.disabled || !toggle.dataset.override ? null : toggle.checked };
}
// Older Mac nodes advertised Codex only, without a mode catalogue.
const legacyCodexPermissions = Object.entries({
  "": ["CLI default", "Use the permissions configured in Codex."],
  ask: ["Ask for approval", "Codex can edit the workspace. You review requests for more access."],
  auto: ["Approve for me", "Codex can edit the workspace and reviews requests for more access."],
  never: ["Never ask", "Codex can edit the workspace. Requests for more access are denied."],
  full: ["Full Access", "No sandbox or command approvals."]
}).map(([id, [label, hint]]) => ({id, label, hint, warn: id === "full"}));
function startPermissionProfile(machine, preset) {
  if (!machine || !preset) return;
  let profile = machine.start_permissions?.[preset];
  if (!machine.start_permissions && preset === "codex" && machine.name === "mac" && machine.codex_start_permissions === true) {
    profile = {modes: legacyCodexPermissions, default: machine.codex_default_permissions};
  }
  if (!Array.isArray(profile?.modes)) return;
  const modes = profile.modes.filter(m => typeof m?.id === "string" && m.id !== "default" && typeof m.label === "string");
  const fallback = modes.find(m => m.id === (profile.default ?? ""));
  if (fallback) return {modes, fallback};
}
function bindStartPermissions(row, prefix, node, preset, saved) {
  $(".start-permissions", row)?.remove();
  const profile = startPermissionProfile(state.nodes.find(n => n.name === node), preset);
  if (!profile) return;
  const setup = prefix === "ac", {modes, fallback} = profile;
  const field = document.createElement("div");
  const id = prefix + "-permissions" + (setup && preset !== "codex" ? "-" + encodeURIComponent(preset) : "");
  field.className = "tp-field start-permissions";
  field.innerHTML = `<label for="${id}">Permissions</label><select id="${id}" aria-describedby="${id}-hint"></select>
    <small id="${id}-hint" aria-live="polite"></small>`;
  const select = $("select", field), hint = $("small", field);
  if (setup) select.dataset.acPermissions = preset;
  else select.add(new Option(`Default (${fallback.label})`, "default"));
  for (const mode of modes) select.add(new Option(mode.label, mode.id));
  select.value = setup ? saved ?? fallback.id : "default";
  const explain = () => {
    const mode = modes.find(m => m.id === select.value) || fallback;
    hint.classList.toggle("warn", mode.warn === true);
    const scope = setup ? " Applies to new, resumed and automated sessions."
      : select.value === "default" ? "" : " This launch only.";
    hint.textContent = (mode.hint || "") + scope;
  };
  select.onchange = explain;
  explain();
  row.append(field);
}
function syncIsolatedPermissions(row, isolated) {
  const field = $(".start-permissions", row);
  if (!field) return;
  field.classList.toggle("hidden", isolated);
  $("select", field).disabled = isolated;
  row.classList.toggle("hidden", !row.querySelector(":scope > :not(.hidden)"));
}
function startPermissionsOption(row, isolated = false) {
  const select = $(".start-permissions select", row);
  // A missing override follows this machine. An explicit empty value follows the CLI.
  return !isolated && select && !select.disabled && select.selectedIndex >= 0 && select.value !== "default"
    ? {permissions: select.value} : {};
}
function bindModelOptions(row, model, effort, opts, current, setup = false) {
  // With no initial data, refresh just the choices, keeping compatible unsaved selections.
  const chosenModel = current ? current.model : model?.value;
  const chosenEffort = current ? current.effort : effort?.value;
  const fill = (select, placeholder, values, value, label) => {
    select.replaceChildren(new Option(placeholder, ""),
      ...[...new Set(values)].map((v) => new Option(label(v), v, false, v === value)));
  };
  if (model) {
    const models = (opts.models || []).filter(Boolean);
    if (chosenModel) models.push(chosenModel); // A current or unsaved model may have left the catalog.
    const label = (v) => modelLabel(v, opts);
    const placeholder = opts.default_model ? `Default (${label(opts.default_model)})`
      : label("") || (setup ? "Agent's default model" : "Machine default");
    fill(model, placeholder, models, chosenModel, label);
    for (const option of model.options) option.title = option.value || opts.default_model || "";
  }
  const fast = bindFastMode(row, opts, current, setup);
  const allLevels = [...(opts.efforts || [])];
  if (!opts.efforts_by_model && current?.effort) allLevels.push(current.effort);
  const update = (value) => {
    const id = model?.value || opts.default_model || "";
    fast?.(id);
    if (!effort) return;
    const supported = opts.efforts_by_model?.[id];
    const levels = Array.isArray(supported) ? supported : allLevels;
    const fallback = levels.includes(opts.default_effort) ? opts.default_effort : opts.recommended_efforts?.[id];
    const placeholder = levels.includes(fallback) ? `Default (${effortLabel(fallback)})`
      : setup ? "Default effort" : "Machine default";
    fill(effort, placeholder, levels, value, effortLabel);
    effort.disabled = !levels.length;
  };
  update(chosenEffort);
  if (model) model.onchange = () => update(effort?.value);
}
function fillSessionOptions(row, prefix, node, preset, current = {}) {
  const field = (key, label) => `<label class="tp-field"><span>${label}</span><select id="${prefix}-${key}"></select></label>`;
  const draw = (opts, initial) => {
    const model = $(`#${prefix}-model`, row), effort = $(`#${prefix}-effort`, row);
    const hasModel = Boolean(opts?.models?.length || (opts && (initial ? initial.model : model?.value)));
    const hasEffort = Boolean(opts?.efforts?.length);
    if (hasModel !== Boolean(model)) {
      if (hasModel) row.insertAdjacentHTML("afterbegin", field("model", "Model"));
      else model.parentElement.remove();
    }
    if (hasEffort !== Boolean(effort)) {
      if (hasEffort) row.insertAdjacentHTML("beforeend", field("effort", "Effort"));
      else effort.parentElement.remove();
    }
    bindModelOptions(row, $(`#${prefix}-model`, row), $(`#${prefix}-effort`, row), opts || {}, initial);
    row.classList.toggle("hidden", !row.querySelector(":scope > :not(.hidden)"));
  };
  if (current) {
    if (prefix === "new" || prefix === "am") bindStartPermissions(row, prefix, node, preset);
    const cached = nodeOptions(node, preset);
    draw(cached || (current.model && {agent: current.agent, models: [current.model], efforts: current.effort ? [current.effort] : []}), current);
  }
  watchModelOptions(row, node, preset, opts => draw(opts));
}
// Pick a native conversation, never a terminal by its display name.
function historyPicker(root, go, task = false) {
  root.classList.add("resume-picker");
  root.innerHTML = `<label class="field"><span class="resume-head">Conversation<small class="muted hidden">All folders</small></span>
    <input type="search" placeholder="Search by title, task or folder…" maxlength="200" autocomplete="off"></label>
    <div class="resume-rows" role="radiogroup" aria-label="Existing conversations"></div>
    <div class="resume-status small muted" role="status"></div>
    <button type="button" class="btn ghost sm hidden">Load more</button>
    <small class="muted resume-hint"></small>`;
  const input = $("input", root), list = $(".resume-rows", root), status = $("[role=status]", root), more = $("button", root);
  let node, agent, selectedPreset, project, allFolders, offset, revision = 0, delay, controller;
  const selection = () => $("input:checked", list)?._chat;
  const sync = () => {
    const h = selection();
    go.disabled = !h;
    go.textContent = task ? (h?.running ? "Add chat" : "Resume & add") : (h?.running ? "Open chat" : "Resume");
    const hint = $(".resume-hint", root);
    hint.textContent = h?.external
      ? (task ? "Adding this chat shares its history with this task. No message is sent." :
                "Opens in the original folder as an AIHub session. No message is sent.")
      : (task ? "Adds the original chat to this task. No task brief or message is sent." :
                "Keeps the original folder. No message is sent.");
    const machine = state.nodes.find(n => n.name === node);
    const mode = h && !h.running && !h.isolation_id && startPermissionProfile(machine, selectedPreset)?.fallback;
    if (mode) hint.textContent += " Resumes with " + mode.label + "." + (mode.warn && mode.hint ? " " + mode.hint : "");
    hint.classList.toggle("warn", mode?.warn === true);
  };
  const error = message => { status.classList.add("err"); status.textContent = message; };
  function stop() {
    ++revision;
    clearTimeout(delay);
    controller?.abort();
  }
  function row(h) {
    const taskTitle = h.task && state.tasks.find(t => t.id === h.task)?.title;
    const title = h.title || taskTitle || (h.external ? "Untitled chat" : histTitle(h)) || "Untitled chat";
    const subtitle = [h.task, taskTitle && taskTitle !== title ? taskTitle : "", h.external ? "" : projTitle(h.project)].filter(Boolean);
    const folder = allFolders && h.cwd ? runningFolder(h) : "";
    if (folder && !subtitle.includes(folder)) subtitle.push(folder.length > 44 ? "…" + folder.slice(-43) : folder);
    const shortId = h.conversation.split(":").pop().slice(-8);
    const el = document.createElement("label");
    el.className = "tp-pick-row resume-choice";
    el.title = [title, h.cwd, h.conversation].filter(Boolean).join("\n");
    el.innerHTML = `<input type="radio" name="resume-chat"><span class="resume-info">
        <b>${esc(title)}</b><span>${esc(subtitle.join(" · "))}</span></span>
      <span class="resume-meta">${h.running ? `<strong>Running ${esc(String(h.running).replace(/^tmux:/, ""))}</strong>` :
        `<span>${esc(ago(h.mtime, " ago"))}</span>`}<code>${esc(shortId)}</code></span>`;
    $("input", el)._chat = h;
    return el;
  }
  async function load() {
    const request = ++revision;
    controller = new AbortController();
    const params = new URLSearchParams({node, agent, resumable: 1, q: input.value.trim(), limit: 40, offset});
    if (allFolders) params.set("scope", "all");
    else if (project != null) params.set("project", project);
    more.disabled = true;
    status.classList.remove("err");
    status.textContent = "Loading chats…";
    try {
      const results = await api("/api/history?" + params, {cache:"no-store", signal:controller.signal});
      if (request !== revision || !root.isConnected) return;
      const seen = new Set($$("input", list).map(el => el._chat.conversation));
      for (const h of results) {
        if (h.isolation_id || h.agent !== agent || h.node !== node || h.node_online === false || !h.path ||
            !h.conversation?.startsWith(agent + ":") || (!h.resumable && !h.running) || seen.has(h.conversation)) continue;
        seen.add(h.conversation);
        list.append(row(h));
      }
      if (!offset) list.scrollTop = 0;
      offset += results.length;
      status.textContent = list.childElementCount ? "" : input.value.trim() ? "No matching chats." :
        allFolders ? `No ${AGENTS[agent]?.label || agent} CLI chats to resume. Check that the original folder still exists.` :
        project ? "No chats to resume in this project." : "No project or task chats to resume for this agent.";
      more.classList.toggle("hidden", results.length < 40);
      more.textContent = "Load more";
    } catch (e) {
      if (request !== revision) return;
      error(e.message);
      more.classList.remove("hidden");
      more.textContent = "Retry";
    } finally {
      if (request === revision) more.disabled = false;
    }
  }
  function reset(wait) {
    stop();
    offset = 0;
    list.replaceChildren();
    more.classList.add("hidden");
    status.classList.remove("err");
    status.textContent = "";
    sync();
    if (!CLI_CHATS.has(agent)) {
      status.textContent = "Choose Codex, Gemini or Claude Code to resume a chat.";
      return;
    }
    if (wait) delay = setTimeout(load, 220);
    else load();
  }
  input.oninput = () => reset(true);
  input.onkeydown = e => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); reset(false); }
  };
  list.onchange = () => { status.textContent = ""; sync(); };
  more.onclick = load;
  return {
    start(machine, preset, slug) {
      node = machine;
      selectedPreset = preset;
      agent = nodeOptions(node, preset)?.agent || preset;
      allFolders = state.nodes.find(n => n.name === node)?.resume_all_folders === true;
      $(".resume-head small", root).classList.toggle("hidden", !allFolders);
      project = slug;
      input.value = "";
      reset(false);
    },
    selection, stop, sync, error,
  };
}

async function resumeExisting(h) {
  const session = await post(`/api/nodes/${encodeURIComponent(h.node)}/resume`, {path:h.path, conversation:h.conversation});
  if (session.node !== h.node || !session.id || (session.agent && session.agent !== h.agent)) {
    throw new Error("The original chat could not be verified. Refresh the list and try again.");
  }
  return session;
}

function openProjectSession(slug) {
  const project = state.projects.find((p) => p.slug === slug);
  if (project) openNew(null, null, project.rel, project);
}
function openNew(nodeName, preset, rel, project = null) {
  const nodes = sessionNodes(Boolean(project));
  if (project && !nodes.length) return toast("No connected machine can start sessions in the shared project folder.", true);
  if (!nodes.length) return toast("No connected machine has tmux and agent presets.", true);
  const dlg = $("#dlg-new"), form = $("form", dlg), go = $("button[value=ok]", dlg), modes = $("#new-mode");
  const existing = $("#new-history"), picker = historyPicker(existing, go);
  const options = $("#new-opts"), presets = $("#new-preset");
  const isolation = isolationOption($("#new-isolation"), project?.slug);
  $("#new-isolation").onchange = () => syncIsolatedPermissions(options, isolation.checked());
  let resuming = false, optionsFor = "";
  modes.innerHTML = `<button type="button" data-mode="new" class="on" aria-pressed="true">${ic("plus")}Start new</button>
    <button type="button" data-mode="resume" aria-pressed="false">${ic("clock")}Resume existing</button>`;
  const configure = (p, restore = false) => {
    const machine = $("#new-node").dataset.v;
    isolation.configure(machine, p, !resuming);
    existing.classList.toggle("hidden", !resuming);
    $("#new-fields").classList.toggle("hidden", resuming);
    if (resuming) {
      modelMenus.delete(options);
      picker.start(machine, p, project?.slug);
    } else {
      picker.stop();
      go.textContent = "Start";
      go.disabled = false;
      const key = JSON.stringify([machine, p]);
      fillSessionOptions(options, "new", machine, p, restore && optionsFor === key ? null : {});
      syncIsolatedPermissions(options, isolation.checked());
      optionsFor = key;
    }
  };
  modes.onclick = e => {
    const b = e.target.closest("button");
    if (!b || b.classList.contains("on")) return;
    resuming = b.dataset.mode === "resume";
    for (const item of $$("button", modes)) {
      item.classList.toggle("on", item === b);
      item.setAttribute("aria-pressed", String(item === b));
    }
    configure(presets.dataset.v, true);
  };
  dlg.oncancel = e => { if (form.inert) e.preventDefault(); };
  form.onsubmit = async e => {
    if (!resuming || e.submitter?.value === "cancel") return;
    e.preventDefault();
    const h = picker.selection();
    if (go.disabled || form.inert || !h || e.submitter !== go) return;
    picker.stop();
    form.inert = true;
    go.disabled = true;
    go.textContent = h.running ? "Opening…" : "Resuming…";
    try {
      const s = await resumeExisting(h);
      dlg.close();
      await refresh();
      location.hash = sessHash(s.node, s.id);
    } catch (err) {
      if (dlg.open) { picker.error(err.message); picker.sync(); }
      else toast(err.message, true);
    } finally { form.inert = false; }
  };
  $("#new-title").textContent = project ? `Start an agent in ${project.title}` : "Start an agent";
  $("#new-cwd").readOnly = Boolean(project);
  const pick = (name) => {
    const n = nodes.find((x) => x.name === name) || nodes[0];
    const selected = preset && n.presets.includes(preset) ? preset : n.presets[0];
    choices($("#new-preset"), n.presets.map((p) => ({ value: p, label: AGENTS[p]?.label || p, sub: p, icon: avatar(p, "sm") })), selected, configure);
    configure(selected);
    $("#new-hint").textContent = n.workspace ? `Shared workspace on ${n.name}: ${n.workspace}` : `Path on ${n.name}. Default: home folder.`;
    $("#new-cwd").value = rel ? joinPath(n, rel) : "";
    $("#new-cwd").placeholder = n.workspace ? joinPath(n, "projects/…") : "~/project";
  };
  const first = nodes.find((x) => x.name === nodeName)?.name || nodes[0].name;
  choices($("#new-node"), nodes.map(nodeChoice), first, pick); pick(first);
  dlg.returnValue = "";
  dlg.onclose = async () => {
    picker.stop();
    modes.replaceChildren();
    existing.replaceChildren();
    modelMenus.delete(options);
    if (resuming || dlg.returnValue !== "ok") return;
    try {
      const destination = isolation.checked() ? {project: isolation.project(), isolated: true}
        : project ? { project: project.slug } : { cwd: $("#new-cwd").value };
      const s = await post("/api/launch", { node: $("#new-node").dataset.v, preset: $("#new-preset").dataset.v, ...destination,
        model: $("#new-model")?.value || "", effort: $("#new-effort")?.value || "", ...fastOption($("#new-opts")),
        ...startPermissionsOption(options, isolation.checked()), prompt: $("#new-prompt").value });
      $("#new-prompt").value = ""; toast(`Started ${AGENTS[s.agent]?.label || s.agent} on ${s.node}`);
      await refresh(); location.hash = sessHash(s.node, s.id);
    } catch (e) { toast(e.message, true); }
  };
  dlg.showModal();
}

const sessionTransport = (s) => s.kind === "gui" ? "Desktop" : "tmux";
function sessionSubtitle(s) {
  const agent = s.kind === "gui" && s.chatgpt_view ? "ChatGPT" : agentInfo(s).label;
  return [agent, sessionTransport(s), s.node, STATE_LABEL[sessState(s)], s.cwd].filter(Boolean).join(" · ");
}
function sessionChoice(s) {
  if (s.kind !== "tmux") return {label: s.name || s.id, sub: sessionSubtitle(s), icon: avatar(s, "sm")};
  const label = [runningName(s), runningTaskLabel(s) || s.name].filter(Boolean).join(" · ");
  const sub = [s.node, STATE_LABEL[sessState(s)], runningModel(s), ago(s.activity, " ago"), runningFolder(s)].filter(Boolean).join(" · ");
  return {label, sub, icon: avatar(s, "sm")};
}

const taskSessionDialog = $("#dlg-task-session");
const taskSessionChoices = $("#ts-target");
const taskSessionFilter = $("#ts-filter");
const taskSessionSave = $("#ts-save");
const taskSessionCancel = $("#ts-cancel");
const taskSessionStatus = $("#ts-status");
let taskSessionChange = null;

function conversationKey(node, conversation) {
  return JSON.stringify([node, conversation]);
}
function startTaskChat(task, node, conversation) {
  return post(`/api/tasks/${encodeURIComponent(task.id)}/reassign-conversation`, {
    node, conversation, resume: true,
    expected_node: task.assignee_node || "",
    expected_session: task.assignee_session || "",
    expected_conversation: task.assignee_conversation || "",
  });
}
function cancelTaskChat(task, operation) {
  return post(`/api/tasks/${encodeURIComponent(task)}/cancel-conversation`, { operation_id: operation });
}
const chatLoadPending = (load) => ["starting", "waiting", "attention"].includes(load?.state);
function chatLoadText(load) {
  if (load?.state === "waiting") return "Waiting for the selected chat to finish…";
  if (load?.state === "attention") return "Waiting for input in the selected chat…";
  if (load?.state === "cancelled") return "Stopped waiting for the chat.";
  if (["failed", "unknown"].includes(load?.state)) return load.detail || "Could not open the selected chat.";
  return "Opening the selected chat…";
}
async function waitForTaskChat(updated, onProgress, active) {
  const operation = updated.conversation_load?.id;
  if (!operation) throw new Error("The hub did not confirm which chat it is opening.");
  let previous;
  while (active()) {
    const load = updated.conversation_load;
    if (load?.id !== operation) throw new Error("The selected chat changed in another window.");
    if (load.state !== previous) onProgress(updated);
    if (!chatLoadPending(load)) return updated;
    previous = load.state;
    await new Promise((resolve) => setTimeout(resolve, 1500));
    if (!active()) return null;
    updated = await api(`/api/tasks/${encodeURIComponent(updated.id)}/conversation-status`);
  }
  return null;
}
function updateTaskSessionControls() {
  const chosen = taskSessionChoices.dataset.v;
  const {pending, loading, operation, cancelling} = taskSessionChange;
  $("#ts-destination").disabled = pending;
  taskSessionCancel.disabled = pending && (!operation || cancelling);
  taskSessionCancel.textContent = pending && operation ? "Stop waiting" : "Cancel";
  taskSessionFilter.disabled = pending || loading;
  taskSessionSave.disabled = pending || loading || !chosen;
}
function renderTaskConversations(change) {
  const query = taskSessionFilter.value.trim().toLowerCase();
  const filtered = change.options.filter((item) => !query || item.search.includes(query));
  const selected = filtered.find((item) => item.value === change.selected);
  choices(taskSessionChoices, filtered, selected?.value, (value) => {
    change.selected = value;
    taskSessionStatus.textContent = "";
    updateTaskSessionControls();
  });
  taskSessionStatus.textContent = filtered.length ? ""
    : change.options.length ? "No matching chats." : "No resumable Claude Code, Codex, or Gemini chats found on connected tmux nodes.";
  updateTaskSessionControls();
}
async function openTaskSession(task) {
  if (!taskSessionDialog) return openAssign(task);
  const expected = conversationKey(task.assignee_node, task.assignee_conversation);
  const change = taskSessionChange = {
    task, selected: expected, options: [], pending: false, loading: true,
  };
  taskSessionFilter.value = "";
  taskSessionChoices.replaceChildren();
  taskSessionChoices.dataset.v = "";
  taskSessionStatus.textContent = "Loading tmux chats…";
  updateTaskSessionControls();
  taskSessionDialog.showModal();
  try {
    const history = await api("/api/history?limit=120");
    if (taskSessionChange !== change || !taskSessionDialog.open) return;
    const chats = history.filter((h) => !h.isolation_id && CLI_CHATS.has(h.agent)
      && h.conversation?.startsWith(h.agent + ":") && (h.running || h.resumable));
    chats.sort((a, b) => Number(Boolean(b.running)) - Number(Boolean(a.running)));
    change.options = chats.map((h) => {
      const label = histTitle(h);
      const group = h.running ? "Loaded" : "Not loaded";
      const sub = [agentInfo(h.agent).label, h.running && String(h.running).replace(/^tmux:/, ""), h.node, h.cwd].filter(Boolean).join(" · ");
      return {label, sub, group, value: conversationKey(h.node, h.conversation),
        icon: avatar(h.agent, "sm"), search: [label, sub, group].join(" ").toLowerCase()};
    });
    change.loading = false;
    renderTaskConversations(change);
  } catch (error) {
    if (taskSessionChange !== change || !taskSessionDialog.open) return;
    change.loading = false;
    taskSessionStatus.textContent = error.message;
    updateTaskSessionControls();
  }
}
async function openConversationRun(task) {
  if (state.conversationResumes.has(task.id)) return;
  const stillOpen = () => state.panel === "task" && state.taskId === task.id;
  state.conversationResumes.add(task.id);
  if (stillOpen()) renderTaskPanel();
  try {
    const initial = await startTaskChat(task, task.assignee_node, task.assignee_conversation);
    const updated = await waitForTaskChat(initial, applyTaskUpdate, stillOpen);
    if (updated?.conversation_load.state === "ready" && stillOpen()) {
      await refresh().catch(() => {});
      if (stillOpen() && !$$("dialog[open]").length) openAssign(updated);
    }
  } catch (error) {
    toast(error.message, true);
  } finally {
    state.conversationResumes.delete(task.id);
    if (stillOpen()) renderTaskPanel();
  }
}
taskSessionFilter?.addEventListener("input", () => renderTaskConversations(taskSessionChange));
taskSessionDialog?.addEventListener("cancel", (event) => {
  if (taskSessionChange?.pending) event.preventDefault();
});
taskSessionDialog?.querySelector("form").addEventListener("submit", async (event) => {
  if (event.submitter === taskSessionCancel && !taskSessionChange.pending) return;
  event.preventDefault();
  const change = taskSessionChange;
  if (event.submitter === taskSessionCancel) {
    if (taskSessionCancel.disabled) return;
    change.cancelling = true;
    updateTaskSessionControls();
    try {
      const task = await cancelTaskChat(change.task.id, change.operation);
      taskSessionDialog.close();
      applyTaskUpdate(task);
    } catch (error) {
      taskSessionStatus.textContent = error.message;
    } finally {
      change.cancelling = false;
      if (taskSessionChange === change) updateTaskSessionControls();
    }
    return;
  }
  if (taskSessionSave.disabled) return;
  const [node, conversation] = JSON.parse(taskSessionChoices.dataset.v);
  change.pending = true;
  change.operation = null;
  taskSessionStatus.textContent = chatLoadText();
  updateTaskSessionControls();
  const active = () => taskSessionChange === change && taskSessionDialog.open;
  try {
    const initial = await startTaskChat(change.task, node, conversation);
    const task = await waitForTaskChat(initial, (updated) => {
      change.task = updated;
      change.operation = updated.conversation_load.id;
      taskSessionStatus.textContent = chatLoadText(updated.conversation_load);
      applyTaskUpdate(updated);
      updateTaskSessionControls();
    }, active);
    if (task?.conversation_load.state === "ready" && active()) {
      taskSessionDialog.close();
      if (state.panel === "task" && state.taskId === task.id) $("#t-assign").focus({preventScroll: true});
      toast("Task chat ready.");
    }
  } catch (error) {
    if (active()) taskSessionStatus.textContent = error.message;
  } finally {
    change.pending = false;
    if (taskSessionChange === change) updateTaskSessionControls();
  }
});

function agentTargets(node, exclude, forRun = false) {
  const n = state.nodes.find((x) => x.name === node);
  return agentsRunning().filter((s) => !s.isolation_id && s.node === node && !sameS(s, exclude))
    .map((s) => ({
      ...sessionChoice(s), value: "s:" + s.id,
      group: forRun ? "Existing sessions" : "", disabled: forRun && sessState(s) !== "idle",
    }))
    .concat((n?.tmux ? n.presets : []).map((p) => ({
      value: "new:" + p, label: `New ${AGENTS[p]?.label || p} session`, sub: "tmux", icon: avatar(p, "sm"),
      group: forRun ? "New session" : "",
    })));
}
const assignDialog = $("#dlg-assign");
const assignMessage = $("#as-message");
const assignStatus = $("#as-status");
const assignExpand = $("#as-expand");
const assignDrafts = new Map();
let assignTask = null, assignPreview = null, assignGeneration = 0, assignSending = false;

function setAssignExpanded(expanded) {
  assignDialog.classList.toggle("expanded", expanded);
  assignExpand.setAttribute("aria-pressed", String(expanded));
  assignExpand.textContent = expanded ? "Collapse" : "Expand";
}
assignExpand.onclick = () => setAssignExpanded(!assignDialog.classList.contains("expanded"));

function assignTarget() {
  const node = $("#as-node").dataset.v, target = $("#as-target").dataset.v;
  if (!node || !target) return null;
  return target.startsWith("new:") ? { node, preset: target.slice(4) } : { node, session: target.slice(2) };
}

function updateAssignControls() {
  const ready = Boolean(assignPreview);
  assignMessage.disabled = !ready;
  assignMessage.readOnly = assignSending;
  $("#as-destination").disabled = assignSending || Boolean(assignTask?.assignee_conversation);
  $("#as-cancel").disabled = assignSending;
  $("#as-run").disabled = !ready || assignSending || !assignMessage.value.trim();
  if (ready) {
    $("#as-reset").textContent = "Reset message";
    $("#as-reset").classList.toggle("hidden", assignMessage.value === assignPreview.message);
    $("#as-reset").disabled = assignSending;
  }
}

async function loadAssignPreview(review = false) {
  const generation = ++assignGeneration;
  const target = assignTarget();
  const header = $("#as-header"), reset = $("#as-reset");
  assignPreview = null;
  assignMessage.value = "";
  header.classList.add("hidden");
  reset.classList.add("hidden");
  assignStatus.textContent = target ? "Preparing message…" : "Choose an available agent.";
  updateAssignControls();
  if (!target) return;
  try {
    const preview = await post(`/api/tasks/${encodeURIComponent(assignTask.id)}/preview-run`, target);
    if (generation !== assignGeneration) return;
    assignPreview = preview;
    header.textContent = preview.header.trimEnd();
    header.classList.remove("hidden");
    assignMessage.value = assignDrafts.get(JSON.stringify(target)) ?? preview.message;
    // Textareas normalize line endings. Compare and reset using the displayed form.
    preview.message = preview.message.replace(/\r\n?/g, "\n");
    assignStatus.textContent = review ? "The task changed. Review the message before running again." : "";
  } catch (error) {
    if (generation !== assignGeneration) return;
    assignStatus.textContent = error.message;
    reset.textContent = "Retry preview";
    reset.disabled = false;
    reset.classList.remove("hidden");
  }
  updateAssignControls();
}

function openAssign(t) {
  if (!state.nodes.length) return toast("No machines connected.", true);
  assignTask = t;
  assignDrafts.clear();
  setAssignExpanded(false);
  const project = state.projects.find((p) => p.slug === t.project);
  const projectTargets = project ? sessionsForProject(project) : [];
  const pick = (node) => {
    const items = agentTargets(node, null, true);
    if (t.assignee_conversation && node === t.assignee_node) {
      const value = "s:" + t.assignee_session;
      const assigned = items.find((item) => item.value === value);
      if (assigned) {
        assigned.label = t.assignee_title || assigned.label;
        assigned.disabled = false; // The hub just confirmed readiness; preview rechecks it.
      } else if (t.assignee_session) {
        items.unshift({value, label: t.assignee_title || t.assignee_session, sub: node, icon: avatar(t.assignee, "sm")});
      }
    }
    const available = items.filter((item) => !item.disabled);
    const preferred = t.assignee_session
      ? available.find((item) => node === t.assignee_node && item.value === "s:" + t.assignee_session)
      : available.find((item) => projectTargets.some((s) => node === s.node && item.value === "s:" + s.id)) || available[0];
    choices($("#as-target"), items, preferred?.value, () => loadAssignPreview());
    loadAssignPreview();
    if (!preferred && t.assignee_conversation) {
      assignStatus.textContent = "The assigned chat is unavailable for this run. Check its terminal before retrying.";
    } else if (!preferred && t.assignee_session) {
      assignStatus.textContent = node === t.assignee_node
        ? "The assigned session is unavailable for this run. Choose a session."
        : "Choose a session on this machine.";
    }
  };
  const first = state.nodes.find((n) => n.name === t.assignee_node)?.name
    || projectTargets.find((s) => sessState(s) === "idle")?.node
    || state.nodes.find((n) => agentTargets(n.name, null, true).some((item) => !item.disabled))?.name
    || state.nodes[0].name;
  choices($("#as-node"), state.nodes.map(nodeChoice), first, pick); pick(first);
  assignDialog.showModal();
}
assignMessage.oninput = () => {
  const key = JSON.stringify(assignTarget());
  if (assignMessage.value === assignPreview.message) assignDrafts.delete(key);
  else assignDrafts.set(key, assignMessage.value);
  updateAssignControls();
};
$("#as-reset").onclick = () => {
  if (!assignPreview) return loadAssignPreview();
  assignDrafts.delete(JSON.stringify(assignTarget()));
  assignMessage.value = assignPreview.message;
  updateAssignControls();
};
assignDialog.onclose = () => { ++assignGeneration; };
assignDialog.oncancel = (event) => { if (assignSending) event.preventDefault(); };
async function openApprovedTaskChat(task, target, origin) {
  if (task.status !== "in_progress") return;
  const id = task.id;
  const atOrigin = () => location.hash === origin.hash && state.taskPanelEpoch === origin.epoch
    && state.panel === "task" && state.taskId === id && !$("dialog[open]");
  while (atOrigin() && task?.assignee_node === target.node) {
    if (task.assignee_session) {
      if (target.session && task.assignee_session !== target.session) return;
      applyTaskUpdate(task);
      if (atOrigin()) location.hash = sessHash(task.assignee_node, task.assignee_session, id);
      return;
    }
    if (task.phase !== "submitting" && task.phase !== "running") return;
    await new Promise((resolve) => setTimeout(resolve, 750));
    if (!atOrigin()) return;
    const tasks = await api("/api/tasks").catch(() => null);
    if (tasks) task = tasks.find((candidate) => candidate.id === id);
  }
}
assignDialog.querySelector("form").onsubmit = async (event) => {
  if (event.submitter?.id === "as-cancel") return;
  event.preventDefault();
  if (!assignPreview || assignSending || !assignMessage.value.trim()) return;
  const id = assignTask.id;
  const origin = {hash: location.hash, epoch: state.taskPanelEpoch};
  const body = { ...assignTarget(), preview_revision: assignPreview.revision, message: assignMessage.value };
  assignSending = true;
  assignStatus.textContent = "Submitting the task…";
  updateAssignControls();
  let updated;
  try {
    updated = await post(`/api/tasks/${encodeURIComponent(id)}/assign`, body);
  } catch (error) {
    assignSending = false;
    if (error.status === 409) { await loadAssignPreview(true); return; }
    assignStatus.textContent = error.message;
    updateAssignControls();
    return;
  }
  assignSending = false;
  assignDialog.close();
  const task = updated.task || updated;
  applyTaskUpdate(task);
  if (task.id === id) openApprovedTaskChat(task, body, origin);
  await refresh().catch(() => {});
};

const reviewDialog = $("#dlg-request-changes");
function openRequestChanges(t) {
  reviewDialog.dataset.task = t.id;
  $("#review-reason").value = t.review_feedback || t.result_note || "";
  reviewDialog.showModal();
}
reviewDialog.querySelector("form").onsubmit = async (event) => {
  if (event.submitter?.value === "cancel") return;
  event.preventDefault();
  const button = $("#review-submit"), reason = $("#review-reason").value.trim();
  if (button.disabled || !reason) return;
  const id = reviewDialog.dataset.task;
  button.disabled = true;
  try {
    const updated = await post(`/api/tasks/${encodeURIComponent(id)}/request-changes`, { reason });
    if (reviewDialog.open && reviewDialog.dataset.task === id) reviewDialog.close();
    applyTaskUpdate(updated);
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
};

function openTaskDlg(status, project) {
  $("#nt-status").value = status || "todo";
  const def = project !== undefined ? project : state.project === GENERAL ? "" : state.project || state.projects[0]?.slug || "";
  $("#nt-project").innerHTML = state.projects.map((p) => `<option value="${esc(p.slug)}" ${p.slug === def ? "selected" : ""}>${esc(p.title)}</option>`).join("") +
    `<option value="" ${def === "" ? "selected" : ""}>General (no project)</option>`;
  for (const id of ["#nt-title", "#nt-desc", "#nt-due", "#nt-tags", "#nt-check", "#nt-accept"]) $(id).value = "";
  $("#dlg-task").showModal(); $("#nt-title").focus();
}
$("#btn-task").onclick = () => openTaskDlg("todo");
$("#dlg-task").onclose = async () => {
  if ($("#dlg-task").returnValue !== "ok" || !$("#nt-title").value.trim()) return;
  try {
    const t = await post("/api/tasks", { title: $("#nt-title").value.trim(), description: $("#nt-desc").value, project: $("#nt-project").value,
      priority: $("#nt-priority").value, due: $("#nt-due").value, status: $("#nt-status").value,
      tags: $("#nt-tags").value.split(",").map((x) => x.trim()).filter(Boolean),
      checklist: $("#nt-check").value.split("\n").map((x) => x.trim()).filter(Boolean).map((text) => ({ text, done: false })),
      acceptance: $("#nt-accept").value.split("\n").map((x) => x.trim()).filter(Boolean).map((text) => ({ text, state: "" })) });
    toast(`Created ${t.id}`); await refresh(); location.hash = "#t/" + encodeURIComponent(t.id);
  } catch (e) { toast(e.message, true); }
};

function openProjectDlg() {
  $("#np-name").value = "";
  $("#np-desc").value = "";
  $("#np-session").disabled = !sessionNodes(true).length;
  $("#dlg-project").returnValue = "";
  $("#dlg-project").showModal();
}
$("#dlg-project").onclose = async () => {
  const action = $("#dlg-project").returnValue;
  if (!["ok", "setup"].includes(action) || !$("#np-name").value.trim()) return;
  try {
    const p = await post("/api/projects", { name: $("#np-name").value.trim(), description: $("#np-desc").value });
    toast(`Created ${p.rel}`);
    await refresh();
    setProject(p.slug);
    if (action === "setup") openProjectSession(p.slug);
  }
  catch (e) { toast(e.message, true); }
};

let editPath = null;
async function openEditor(rel, isNew) {
  const dlg = $("#dlg-edit");
  let body = "# Title\n\nWhat agents should know.\n";
  if (!isNew) {
    try { body = String(await api(freshFileUrl(rel), {cache:"no-store"})); }
    catch (e) { return toast(e.message, true); }
  }
  editPath = rel;
  $("#ed-title").textContent = isNew ? "New shared memory note" : `Edit ${base(rel)}`;
  $("#ed-name").classList.toggle("hidden", !isNew);
  $("#ed-name").value = "";
  $("#ed-text").value = body;
  $("#ed-share").hidden = !isNew;
  $("#ed-error").hidden = true;
  dlg.returnValue = "";
  dlg.showModal();
}
$("#dlg-edit form").onsubmit = async e => {
  if (e.submitter?.value !== "ok") return;
  e.preventDefault();
  const save = e.submitter;
  if (save.disabled) return;
  let rel = editPath;
  const create = rel.endsWith("/");
  const error = $("#ed-error");
  error.hidden = true;
  const report = message => { error.textContent = message; error.hidden = false; };
  if (create) {
    const n = $("#ed-name").value.trim().replace(/\s+/g, "-");
    if (!/^[\p{L}\p{N}_-][\p{L}\p{N}\p{M}_.-]{0,119}$/u.test(n)) return report("Use letters, numbers, spaces, dashes or underscores for the note name.");
    rel += /\.(md|txt)$/i.test(n) ? n : n + ".md";
  }
  const headers = create ? {"If-None-Match":"*"} : {};
  save.disabled = true;
  try {
    await api(fsUrl(rel), {method:"PUT", headers, body:$("#ed-text").value});
    $("#dlg-edit").close();
    toast(`Saved ${rel}`);
    await refresh();
    if (state.route === "memory") renderView();
    previewFile(rel);
  } catch (err) { report(err.message); }
  finally { save.disabled = false; }
};

/* ---------- agent session ---------- */
let desktopTuiView = null;
let desktopTuiRead = null;
let desktopTuiOperation = null;
let desktopTuiTerminal = null;
let chatgptRenderedView = null;
const compactChatgptSidebar = matchMedia("(max-width: 720px)");
let composerSending = null;
const desktopBindings = new Map();
const desktopDrafts = new Map();
let reloadSessionHash = performance.getEntriesByType("navigation")[0]?.type === "reload" ? location.hash : null;
let chatgptLaunchHash = new URLSearchParams(location.search).get("view") === "chatgpt"
  && location.hash.startsWith("#s/") ? location.hash : null;
const hasDesktopTui = (s) => s?.kind === "gui" && s.desktop_tui === true;
const hasDesktopTerminal = (s) => hasDesktopTui(s) && s.desktop_terminal === true;
const hasChatgptView = (s) => s?.kind === "gui" && s.chatgpt_view === true;
const readsNativeConversation = (s = state.cur, tab = state.tab) => s?.native_chat === true && tab === "chat";
const nativeChatWaiting = () => readsNativeConversation() && ["busy", "attention"].includes(state.read?.state);
const nativeBinding = (s) => typeof s?.conversation_id === "string" && s.conversation_id.trim() ? s.conversation_id : "";
const usesNativeDesktop = (s = state.cur, tab = state.tab) => hasDesktopTerminal(s)
  && (tab === "tui" || (tab === "chatgpt" && hasChatgptView(s)));
const hasTerminal = (s) => s?.kind === "tmux";
const desktopConversationId = (s) => s?.kind === "gui" ? desktopBindings.get(sessionTabKey(s)) : undefined;
const editorText = (view) => view?.draftEmpty ? "" : (view?.draft || "").replace(/\r\n?/g, "\n");
const usesDesktopComposer = () => state.cur?.kind === "gui"
  && !readsNativeConversation()
  && (state.tab === "tui" || state.tab === "chatgpt" || Boolean(desktopConversationId(state.cur)));
const canAttachDesktopImages = () => readsNativeConversation() && state.cur?.desktop_image_upload === true
  && Boolean(nativeBinding(state.cur)) && !state.nativeChatInvalid;
const canAttachFiles = () => chosenFollowup(sessionFollowup) ? !!followupAttachments(state.cur, sessionIsolation())
  : Boolean(state.cur && !sessionIsolation() && !usesDesktopComposer()
  && (canAttachDesktopImages() || !(state.cur.kind === "gui" && (readsNativeConversation() || sessionTaskMember()))));
const sessionImagesOnly = () => chosenFollowup(sessionFollowup)
  ? followupAttachments(state.cur, sessionIsolation()) === "images" : canAttachDesktopImages();
const canChooseWorkspaceFiles = () => canAttachFiles() && !chosenFollowup(sessionFollowup) && hasTerminal(state.cur);
const desktopImageName = /\.(png|jpe?g|webp|gif)$/i;
const desktopImageAccept = "image/png,image/jpeg,image/webp,image/gif,.png,.jpg,.jpeg,.webp,.gif";
const isDesktopImage = (file) => !file.workspacePath && desktopImageName.test(file.name);
const mappedDesktopView = () => usesDesktopComposer() && desktopTuiView?.mapped
  && desktopTuiView.key === desktopDraftKey(state.cur) ? desktopTuiView : null;
const hasDraftConflict = (view) => Boolean(view?.recovery ||
  (view?.edit && view.canEdit && view.edit.base !== view.draft));
const tuiOperationStatus = {draft: "Applying the desktop draft…", submit: "Sending the reviewed desktop draft…"};

function sessionTabKey(s) {
  return "aihub.session-tab." + JSON.stringify([s.node, s.id]);
}
function desktopDraftKey(s) {
  return JSON.stringify([s.node, s.id, desktopConversationId(s) || ""]);
}
function savedSessionTab(s) {
  try { return sessionStorage.getItem(sessionTabKey(s)); } catch { return null; }
}
function canShowSessionTab(s, tab) {
  if (state.sessionTaskExplicitMember && s.kind === "gui") return tab === "chat";
  return tab === "chat" || (tab === "screen" && hasTerminal(s)) || (tab === "tui" && hasDesktopTui(s))
    || (tab === "chatgpt" && hasChatgptView(s));
}
function syncSessionTabs(s, retryOpenConflict = false) {
  const activeTui = state.tab === "tui" && s.kind === "gui";
  const activeChatgpt = state.tab === "chatgpt" && s.kind === "gui";
  const tui = canShowSessionTab(s, "tui") || activeTui;
  const chatgpt = canShowSessionTab(s, "chatgpt");
  const activeNative = usesNativeDesktop(s);
  const chatgptPreview = activeChatgpt && !activeNative;
  $('#tabs [data-tab="tui"]').classList.toggle("hidden", !tui);
  $('#tabs [data-tab="chatgpt"]').classList.toggle("hidden", !chatgpt && !activeChatgpt);
  $('#tabs [data-tab="screen"]').classList.toggle("hidden", !hasTerminal(s));
  $("#tabs").classList.toggle("hidden", hasTerminal(s) && !state.sessionTaskId);
  $("#session").classList.toggle("has-desktop-tui", tui || chatgpt || activeChatgpt);
  $("#desktop-tui").classList.toggle("hidden", !activeTui && !activeNative);
  $("#chatgpt-view").classList.toggle("hidden", !chatgptPreview);
  if (!usesDesktopComposer()) {
    if (desktopTuiView) clearDesktopTui();
    else renderDesktopComposer();
    return;
  }
  const key = desktopDraftKey(s);
  if (desktopTuiView && desktopTuiView.key !== key) clearDesktopTui();
  const entering = !desktopTuiView;
  const view = desktopTuiView = desktopTuiView || desktopDrafts.get(key) || {session: s, key};
  const bound = Boolean(desktopConversationId(s));
  const native = hasDesktopTerminal(s);
  const promoted = !view.mapped && (bound || activeNative || (activeChatgpt && chatgpt));
  if (promoted) {
    view.mapped = true;
    desktopDrafts.set(key, view);
  }
  const viewChanged = Boolean(view.chatgptMode) !== chatgptPreview;
  if (viewChanged) {
    abortDesktopTuiRead();
    view.chatgptFresh = false;
  }
  view.chatgptMode = chatgptPreview;
  const wasAvailable = view.available;
  view.available = activeChatgpt ? chatgpt : hasDesktopTui(s) && (!view.mapped || bound || native);
  if (!view.available && wasAvailable) {
    abortDesktopTuiRead();
    cancelDesktopSubmission(view);
    view.canEdit = false;
    invalidateDesktopDraft(view);
  }
  if (activeChatgpt && !chatgpt) {
    view.chatgpt = null;
    view.chatgptFresh = false;
  }
  if (activeNative) {
    if (!desktopTuiTerminal) showDesktopTerminal(view, retryOpenConflict);
  } else stopDesktopTerminal();
  renderDesktopTui();
  if (view.mapped && view.available && (entering || promoted || !wasAvailable || viewChanged)) reviewDesktopDraft();
}
function stopDesktopTerminal() {
  const active = desktopTuiTerminal;
  desktopTuiTerminal = null;
  active?.terminal?.stop();
}
function abortDesktopTuiRead() {
  const reading = desktopTuiRead;
  desktopTuiRead = null;
  reading?.controller.abort();
}
function cancelDesktopSubmission(view) {
  clearTimeout(view.draftTimer);
  view.draftTimer = null;
  view.sending = false;
  if (desktopComposition?.view === view) desktopComposition = null;
}
function clearDesktopTui() {
  stopDesktopTerminal();
  abortDesktopTuiRead();
  if (desktopTuiView) {
    cancelDesktopSubmission(desktopTuiView);
    desktopTuiView.canEdit = false;
    desktopTuiView.available = false;
    desktopTuiView.chatgptFresh = false;
    invalidateDesktopDraft(desktopTuiView);
  }
  desktopTuiView = null;
  renderDesktopTui();
}
async function showDesktopTerminal(view, retryOpenConflict = false) {
  if (desktopTuiView !== view || !usesNativeDesktop() || desktopTuiTerminal) return;
  const opener = document.activeElement;
  const reopen = $("#desktop-tui-reopen");
  let focusOnReady = opener === document.body || opener === reopen || opener === $('#tabs [aria-pressed="true"]');
  const active = {terminal: null};
  desktopTuiTerminal = active;
  renderDesktopTui();
  try {
    const {DesktopTerminal} = await import("/desktop-terminal.js?v=native-tui-focus");
    if (desktopTuiTerminal !== active) return;
    active.terminal = new DesktopTerminal({
      host: $("#desktop-terminal"), path: sid(view.session) + "/tui/terminal", api, post,
      retryOpenConflict,
      canSend: () => desktopTuiTerminal === active && !desktopTuiOperation && !composerSending && !view.sending,
      focusControls: () => ($("#desktop-tui-navigation button:not(:disabled)") || $("#desktop-tui-navigation")).focus(),
      onChange: () => {
        if (desktopTuiTerminal !== active) return;
        renderDesktopTui();
        if (!focusOnReady || !active.terminal.ready) return;
        focusOnReady = false;
        const focused = document.activeElement;
        if (focused === opener || (opener === reopen && focused === document.body)) active.terminal.focus();
      },
    });
    await active.terminal.start();
  } catch {
    if (desktopTuiTerminal !== active) return;
    active.error = "The terminal renderer is unavailable.";
    renderDesktopTui();
  }
}
function renderDesktopTui() {
  const view = desktopTuiView, operation = desktopTuiOperation;
  const terminalVisible = Boolean(view && usesNativeDesktop());
  const terminal = desktopTuiTerminal?.terminal;
  const terminalError = terminalVisible && (desktopTuiTerminal?.error || (terminal?.closed ? terminal.status : ""));
  const pending = view && sameS(operation?.session, view.session) ? tuiOperationStatus[operation.kind] : "";
  const reading = view && desktopTuiRead?.view === view;
  const busy = Boolean(operation || composerSending || view?.sending);
  const conflict = hasDraftConflict(view);
  $("#desktop-terminal").classList.toggle("hidden", !terminalVisible);
  $("#desktop-tui-navigation").classList.toggle("hidden", !terminalVisible);
  $$("#desktop-tui-navigation [data-terminal-key]").forEach((button) => {
    button.disabled = busy || !terminal?.ready;
  });
  $("#desktop-tui-reopen").classList.toggle("hidden", !terminalError);
  const inputError = terminalVisible && !terminal?.closed && terminal?.inputError;
  const resume = $("#desktop-tui-resume-input");
  resume.classList.toggle("hidden", !inputError);
  resume.disabled = busy || Boolean(terminal?.inputPending);
  const refreshDraft = $("#desktop-tui-refresh");
  refreshDraft.classList.toggle("hidden", !view);
  refreshDraft.textContent = view?.chatgptMode ? "Refresh view" : "Review draft";
  refreshDraft.disabled = busy || Boolean(reading) || Boolean(terminal?.inputPending) || !view?.available;
  const draft = $("#desktop-tui-draft"), editor = $("#desktop-tui-editor");
  const desktopDraft = view?.draft || "";
  if (draft.textContent !== desktopDraft) draft.textContent = desktopDraft;
  const editValue = view?.edit?.text ?? editorText(view);
  if (editor.value !== editValue) editor.value = editValue;
  const legacy = state.tab === "tui" && !view?.mapped;
  const showEditor = legacy && Boolean(view?.canEdit || view?.edit);
  const showDraft = conflict || (legacy && !showEditor && Boolean(desktopDraft));
  const draftBusy = busy || reading || terminal?.inputPending || !view?.available;
  $("#desktop-tui-review").classList.toggle("hidden", !showEditor && !showDraft);
  $("#desktop-tui-review-label").classList.toggle("hidden", Boolean(view?.mapped));
  editor.classList.toggle("hidden", !showEditor);
  editor.disabled = !view?.canEdit || operation?.kind === "draft";
  draft.classList.toggle("hidden", !showDraft);
  $("#desktop-tui-conflict").classList.toggle("hidden", !conflict);
  $("#desktop-tui-rebase").disabled = draftBusy || !view?.viewId || !view?.canEdit || !view.edit;
  $("#desktop-tui-discard").disabled = draftBusy || (view?.mapped && !view.canEdit);
  $("#desktop-tui-conflict-message").textContent = view?.recovery
    || "The desktop draft changed. Your edit is still here. Review the desktop draft before applying your edit.";
  $("#desktop-tui-apply").classList.toggle("hidden", !showEditor);
  $("#desktop-tui-apply").disabled = draftBusy || conflict || !view?.edit || !view.canEdit || !view.viewId;
  $("#desktop-tui-submit").disabled = draftBusy || !view?.review || Boolean(view?.edit);
  $("#desktop-tui-submit").textContent = operation?.kind === "submit" ? "Sending…" : "Send reviewed draft";

  const draftStatus = view?.note || (!view?.mapped && (view?.edit && !conflict ? "Draft edits have not been applied."
    : view?.review && !view.edit ? "Review the current desktop draft." : ""));
  const status = [terminalError || inputError || terminal?.inputNotice, pending || view?.readError || view?.bindingWarning || draftStatus].filter(Boolean).join(" ");
  if ($("#desktop-tui-status").textContent !== status) $("#desktop-tui-status").textContent = status;
  $("#desktop-tui-read-state").textContent = !view ? ""
    : terminalVisible ? (terminalError ? "Disconnected" : terminal?.status || "Opening the desktop terminal…")
    : reading ? "Reading the desktop draft…"
    : hasDesktopTui(state.cur) ? "Native terminal unavailable. You can review the desktop draft." : "Desktop TUI unavailable.";
  $("#desktop-tui-updated").textContent = terminal?.lastFrame ? "Last frame " + terminal.lastFrame.toLocaleTimeString("en-US") : "";
  renderDesktopComposer();
  if (view?.chatgptMode) renderChatgptView(view, Boolean(reading));
  if (view?.refreshTerminal && terminal?.ready && !terminal.inputPending && !terminal.inputError && !busy) {
    view.refreshTerminal = false;
    terminal.sendKey("F10");
  }
}
function applyChatgptProjection(view, data) {
  view.chatgptFresh = false;
  if (data.stale === true) {
    view.chatgptError = "The desktop is busy. The ChatGPT view will refresh when ready.";
    return;
  }
  const projection = data.chatgpt;
  const scopeWarning = typeof data.binding_warning === "string" ? data.binding_warning : "";
  if (scopeWarning || !projection || !Array.isArray(projection.messages)) {
    view.chatgpt = null;
    view.chatgptError = scopeWarning || "ChatGPT messages are unavailable in the current desktop view.";
    return;
  }
  const messages = projection.messages.filter(message => (message?.role === "user" || message?.role === "assistant")
    && typeof message.text === "string" && message.text.trim());
  const sidebar = [];
  for (const group of Array.isArray(projection.sidebar) ? projection.sidebar : []) {
    if (typeof group?.label !== "string" || !Array.isArray(group.rows)) continue;
    const rows = group.rows.filter(row => typeof row?.label === "string" && row.label.trim());
    if (rows.length) sidebar.push({label: group.label, rows});
  }
  view.chatgpt = {messages, sidebar, partial: projection.partial === true};
  view.chatgptFresh = true;
  view.chatgptError = "";
}
compactChatgptSidebar.addEventListener("change", () => {
  $("#chatgpt-sidebar-disclosure").open = !compactChatgptSidebar.matches;
});
function renderChatgptView(view, reading) {
  const panel = $("#chatgpt-view"), timeline = $("#chatgpt-messages");
  const groups = $("#chatgpt-sidebar-groups"), status = $("#chatgpt-status");
  const sidebarPane = $("#chatgpt-sidebar"), conversationPane = $("#chatgpt-conversation");
  if (chatgptRenderedView !== view) {
    timeline.replaceChildren();
    groups.replaceChildren();
    $("#chatgpt-sidebar-disclosure").open = !compactChatgptSidebar.matches;
    panel.scrollTop = 0;
    sidebarPane.scrollTop = 0;
    conversationPane.scrollTop = 0;
    chatgptRenderedView = view;
  }
  const projection = view?.available ? view.chatgpt : null;
  const text = !view?.available ? "The ChatGPT view is unavailable."
    : view.chatgptError || (!projection ? (reading ? "Loading ChatGPT messages…" : "Waiting for the desktop conversation…")
      : !view.chatgptFresh && reading ? "Refreshing the ChatGPT view…"
      : !projection.messages.length ? "No messages are visible in the desktop conversation."
      : projection.partial ? "Showing visible messages." : "");
  if (status.textContent !== text) status.textContent = text;

  // Keep unchanged message and sidebar elements mounted while the desktop is polled.
  const messages = projection?.messages || [];
  messages.forEach((message, index) => {
    let element = timeline.children[index];
    if (!element) {
      element = document.createElement("article");
      element.setAttribute("role", "listitem");
      element.append(document.createElement("strong"), document.createElement("p"));
      timeline.append(element);
    }
    const appearance = "chatgpt-message " + message.role;
    if (element.className !== appearance) element.className = appearance;
    const speaker = message.role === "user" ? "You" : "ChatGPT";
    if (element.firstElementChild.textContent !== speaker) element.firstElementChild.textContent = speaker;
    if (element.lastElementChild.textContent !== message.text) element.lastElementChild.textContent = message.text;
  });
  while (timeline.children.length > messages.length) timeline.lastElementChild.remove();

  const sidebar = projection?.sidebar || [];
  sidebar.forEach((group, index) => {
    let section = groups.children[index];
    if (!section) {
      section = document.createElement("section");
      section.append(document.createElement("h3"), document.createElement("ul"));
      groups.append(section);
    }
    const title = section.firstElementChild;
    if (title.textContent !== group.label) title.textContent = group.label;
    title.hidden = !group.label.trim();
    const list = section.lastElementChild;
    group.rows.forEach((row, rowIndex) => {
      let item = list.children[rowIndex];
      if (!item) {
        item = document.createElement("li");
        list.append(item);
      }
      if (item.textContent !== row.label) {
        item.textContent = row.label;
        item.title = row.label;
      }
    });
    while (list.children.length > group.rows.length) list.lastElementChild.remove();
  });
  while (groups.children.length > sidebar.length) groups.lastElementChild.remove();
  const sidebarHadFocus = sidebarPane.contains(document.activeElement);
  sidebarPane.classList.toggle("hidden", !sidebar.length);
  if (!sidebar.length && sidebarHadFocus) conversationPane.focus({preventScroll: true});
}

$("#session").addEventListener("keydown", (event) => {
  if (!desktopTuiView?.chatgptMode || event.defaultPrevented || event.isComposing
      || event.altKey || event.ctrlKey || event.metaKey) return;
  const {key, target} = event;
  const panel = $("#chatgpt-view");
  if (key === "F6") {
    if (!panel.contains(target) && !target.closest("#composer, #tabs [data-tab='chatgpt']")) return;
    const panes = [...panel.querySelectorAll("[data-chatgpt-pane]:not(.hidden)")];
    const index = panes.findIndex((pane) => pane.contains(target));
    const step = event.shiftKey ? -1 : 1;
    const next = index < 0 ? (event.shiftKey ? panes.at(-1) : panes[0])
      : panes[(index + step + panes.length) % panes.length];
    if (!next) return;
    event.preventDefault();
    if (next.id === "chatgpt-sidebar" && compactChatgptSidebar.matches) {
      $("#chatgpt-sidebar-disclosure").open = true;
    }
    next.focus({preventScroll: true});
    return;
  }
  if (!target.matches("[data-chatgpt-pane]") || event.shiftKey) return;
  const line = parseFloat(getComputedStyle(target).lineHeight) || 20;
  const page = Math.max(line, target.clientHeight - line);
  switch (key) {
    case "ArrowUp": target.scrollTop -= line; break;
    case "ArrowDown": target.scrollTop += line; break;
    case "PageUp": target.scrollTop -= page; break;
    case "PageDown": target.scrollTop += page; break;
    case "Home": target.scrollTop = 0; break;
    case "End": target.scrollTop = target.scrollHeight; break;
    default: return;
  }
  event.preventDefault();
});
function applyDesktopDraftReview(view, data) {
  if (data.stale === true) {
    invalidateDesktopDraft(view);
    view.readError = "The desktop is busy. Review the draft again when it is ready.";
    return false;
  }
  if (typeof data.draft === "string") {
    if (view.draft !== undefined && view.draft !== data.draft) view.refreshTerminal = true;
    view.draft = data.draft;
    view.draftEmpty = data.draft_empty === true;
  }
  view.viewId = typeof data.view_id === "string" ? data.view_id : "";
  view.bindingWarning = typeof data.binding_warning === "string" ? data.binding_warning : "";
  view.canEdit = data.can_edit === true && typeof data.draft === "string" && !view.bindingWarning;
  view.readError = "";
  view.note = view.canEdit ? "" : "The desktop draft is unavailable.";
  const reviewId = typeof data.review_id === "string" ? data.review_id : "";
  view.review = view.canEdit && data.can_submit === true && view.draft.trim()
    && reviewId && reviewId !== view.attempted ? {draft: view.draft, review_id: reviewId} : null;
  return true;
}
function invalidateDesktopDraft(view) {
  view.review = null;
  view.viewId = "";
}
function reviewDesktopDraft() {
  const view = desktopTuiView;
  if (desktopTuiRead?.view === view) return desktopTuiRead.done;
  if (!view?.available || desktopTuiOperation
      || desktopTuiTerminal?.terminal?.inputPending || composerSending) return;
  if (!view.mapped) invalidateDesktopDraft(view);
  view.readError = "";
  const reading = {view, chatgpt: view.chatgptMode, controller: new AbortController()};
  desktopTuiRead = reading;
  renderDesktopTui();
  reading.done = readDesktopDraft(reading);
  return reading.done;
}
async function readDesktopDraft(reading) {
  const {view} = reading;
  try {
    const data = await api(sid(view.session) + "/tui" + (reading.chatgpt ? "?view=chatgpt" : ""),
      {signal: reading.controller.signal});
    if (desktopTuiRead === reading && desktopTuiView === view) {
      if (reading.chatgpt) applyChatgptProjection(view, data);
      applyDesktopDraftReview(view, data);
      if (view.canEdit && !view.recovery && desktopComposition?.view !== view
          && view.edit?.text === editorText(view)) view.edit = null;
    }
  } catch (error) {
    if (desktopTuiRead === reading && desktopTuiView === view) {
      invalidateDesktopDraft(view);
      view.readError = "Could not review the desktop draft. " + (error.message || "Try again.");
      if (reading.chatgpt) {
        if (error.status === 409 || error.status === 403 || error.status === 404) view.chatgpt = null;
        view.chatgptFresh = false;
        view.chatgptError = "Could not refresh the ChatGPT view. Try again.";
      }
    }
  } finally {
    if (desktopTuiRead === reading) {
      desktopTuiRead = null;
      renderDesktopTui();
      if (view === mappedDesktopView() && view.viewId && !view.sending && !view.draftTimer) queueDesktopDraft(view);
    }
  }
}
function updateDesktopDraft(view, kind, payload) {
  if (desktopTuiView !== view || !view.available || desktopTuiOperation
      || desktopTuiTerminal?.terminal?.inputPending || composerSending) return false;
  abortDesktopTuiRead();
  const operation = {session: view.session, kind};
  desktopTuiOperation = operation;
  view.chatgptFresh = false;
  view.note = "";
  view.readError = "";
  if (kind === "submit") {
    view.attempted = payload.review_id;
    invalidateDesktopDraft(view);
  }
  renderDesktopTui();
  operation.done = writeDesktopDraft(view, kind, payload);
  return operation.done;
}
async function writeDesktopDraft(view, kind, payload) {
  try {
    const data = await post(sid(view.session) + "/tui/" + kind, payload);
    if (kind === "draft") {
      if (!applyDesktopDraftReview(view, data) || !view.canEdit || editorText(view) !== payload.draft) {
        throw new Error("Could not confirm the draft update. Compare it with the current desktop draft.");
      }
      if (view.edit?.text === payload.draft) view.edit = null;
      else if (view.edit) view.edit.base = view.draft;
      if (desktopComposition?.view === view) desktopComposition.base = view.draft;
    } else {
      if (data.ok !== true) throw new Error("Could not confirm that the desktop draft was sent.");
      view.draft = "";
      view.draftEmpty = true;
      view.canEdit = false;
      view.refreshTerminal = true;
      view.note = "Reviewed desktop draft sent.";
      if (desktopTuiView === view) toast(view.note);
    }
    return true;
  } catch (error) {
    invalidateDesktopDraft(view);
    view.note = error.status === 409 ? error.message : kind === "submit"
      ? "Could not confirm that the draft was sent. Check the original conversation before trying again."
      : "Could not confirm the draft update. Compare it with the current desktop draft.";
    if (view.mapped) {
      view.recovery = view.note;
      if (kind === "submit") view.edit = {text: payload.draft.replace(/\r\n?/g, "\n"), base: view.draft};
    }
    if (desktopTuiView === view) toast(view.note, true);
    return false;
  } finally {
    desktopTuiOperation = null;
    if (desktopTuiView !== view) {
      view.canEdit = false;
      invalidateDesktopDraft(view);
    }
    renderDesktopTui();
    if (view === mappedDesktopView() && !view.sending && !view.draftTimer) queueDesktopDraft(view);
  }
}
$("#desktop-tui-refresh").onclick = reviewDesktopDraft;
$("#desktop-tui-resume-input").onclick = () => desktopTuiTerminal?.terminal?.resumeInput();
$("#desktop-tui-reopen").onclick = () => {
  if (!desktopTuiView || !usesNativeDesktop()) return;
  stopDesktopTerminal();
  showDesktopTerminal(desktopTuiView);
};
$("#desktop-tui-navigation").onclick = (event) => {
  const key = event.target.closest("[data-terminal-key]")?.dataset.terminalKey;
  const terminal = desktopTuiTerminal?.terminal;
  if (!key || !terminal?.ready) return;
  terminal.sendKey(key);
  if (event.detail > 0) terminal.focus();
};
$("#desktop-tui-editor").oninput = (event) => {
  const view = desktopTuiView;
  if (!view?.canEdit) return;
  const text = event.target.value;
  view.edit = text === editorText(view) ? null : {text, base: view.edit ? view.edit.base : view.draft};
  view.note = "";
  renderDesktopTui();
};
$("#desktop-tui-rebase").onclick = () => {
  const view = desktopTuiView;
  if (!view?.edit || !view.viewId) return;
  view.edit.base = view.draft;
  view.recovery = "";
  view.note = "";
  if (view.edit.text === editorText(view)) view.edit = null;
  renderDesktopTui();
  if (view === mappedDesktopView()) queueDesktopDraft(view);
};
$("#desktop-tui-discard").onclick = () => {
  if (!desktopTuiView) return;
  desktopTuiView.edit = null;
  desktopTuiView.recovery = "";
  desktopTuiView.note = "";
  renderDesktopTui();
};
$("#desktop-tui-apply").onclick = () => {
  const view = desktopTuiView;
  if (!view?.edit || !view.canEdit || !view.viewId || hasDraftConflict(view)) return;
  updateDesktopDraft(view, "draft", {draft: view.edit.text, view_id: view.viewId});
};
$("#desktop-tui-submit").onclick = () => {
  const view = desktopTuiView;
  if (!view?.review || view.edit) return;
  updateDesktopDraft(view, "submit", view.review);
};

const terminalInput = terminalKeyboard();
function openSession(s, taskContextChanged, initialTab = "") {
  const changed = !sameS(state.cur, s) || state.cur.native_chat !== s.native_chat
    || nativeBinding(state.cur) !== nativeBinding(s) || taskContextChanged;
  state.cur = s;
  state.btw = mountSideQuestion("s");
  if (sessionTaskMember()) mountTaskTimeline();
  if (changed) {
    terminalInput.reset();
    resetChatReader($("#chat"));
    clearDesktopTui();
    Object.assign(state, { lastKey: "", read: null, keysOn: false, msgs: null, first: 0, total: 0, hasMore: false, loadingEarlier: null,
      scrHash: "", screenText: "", tab: "", sessionReadView: "", nativeChatReady: false, nativeChatInvalid: false,
      nativeChatError: "", taskChatError: "", taskChatReady: false, taskChatConversation: sessionTask(s)?.assignee_conversation || "" });
    $("#chat").innerHTML = ""; $("#screen").textContent = "";
    for (const file of state.files) composerUploads.get(file)?.request?.abort();
    state.files = [];
    renderChips();
  }
  const a = agentInfo(s);
  $("#s-avatar").style.setProperty("--c", state.taskTimeline ? "#4764ca" : a.c);
  $("#s-avatar").innerHTML = state.taskTimeline ? ic("tasks") : a.i ? ic(a.i) : esc(a.letter);
  renderMeta(null);
  $("#btn-kill").classList.toggle("hidden", s.kind !== "tmux");
  if (changed) {
    const saved = savedSessionTab(s);
    const requested = chatgptLaunchHash === location.hash && hasChatgptView(s);
    const restored = reloadSessionHash === location.hash;
    chatgptLaunchHash = null;
    reloadSessionHash = null;
    const boundChat = s.native_chat === true && nativeBinding(s);
    const tab = initialTab || (sessionTask(s) ? "chat" : requested ? "chatgpt" : canShowSessionTab(s, saved) ? saved
      : boundChat ? "chat" : hasChatgptView(s) ? "chatgpt" : hasDesktopTerminal(s) ? "tui" : "chat");
    setTab(tab, false, restored && usesNativeDesktop(s, tab));
  } else if (initialTab && initialTab !== state.tab) setTab(initialTab);
  else syncSessionTabs(s);
  renderTerminalKeys();
  poll(changed);
  if (changed && state.tab !== "tui" && state.tab !== "screen" && !usesNativeDesktop(s) && matchMedia("(min-width: 901px)").matches) $("#input").focus();
}
function renderMeta(r) {
  const s = state.cur, node = state.nodes.find((n) => n.name === s.node);
  const isolated = sessionIsolation();
  $("#btn-handoff").classList.toggle("hidden", state.sessionTaskExplicitMember || !!isolated);
  renderIsolationBar($("#s-isolation"), isolated ? [isolated] : []);
  const context = sessionTask(s);
  const task = context || state.tasks.find((t) => t.assignee_session === s.id && t.assignee_node === s.node && t.status !== "done");
  // The open tab may predate a rename. Only display aliases for the same chat.
  const current = state.sessions.find(item => sameS(item, s) && item.agent === s.agent
    && (!s.transcript || item.transcript === s.transcript)
    && (!s.conversation_id || item.conversation_id === s.conversation_id)
    && (!s.conversation || item.conversation === s.conversation));
  const identity = runningIdentity(current || {agent:s.agent, id:s.id});
  const title = context?.title || memberDisplay(identity);
  $("#s-title").textContent = title;
  $("#s-title").title = title;
  $("#back").setAttribute("aria-label", context ? "Back to Task Detail" : "Back");
  const parts = [];
  if (context) parts.push(`<a id="s-task-detail" class="m" href="${taskDetailHash(context.id)}">${ic("back")}Task Detail</a>`);
  if (context && activeTaskTimeline()) {
    parts.push(`<span class="m">${ic("tasks")}${esc(context.id)}</span>`);
  } else {
    if (context && sessionTaskMember(s)) parts.push(`<span class="m">${memberMarkup(sessionTaskMember(s))}</span>`);
    if (identity.handle) parts.push(`<span class="m">${esc(memberTerminal(identity))}</span>`);
    if (r?.title && (!context || r.title !== title)) parts.push(`<span class="m ttl" title="${esc(r.title)}">${esc(r.title)}</span>`);
    const model = r?.session?.model || r?.model || s.model;
    if (model) parts.push(`<span class="m ttl model" title="${esc(model)}">${esc(modelLabel(model))}</span>`);
    if (r?.session?.fast_active === true) parts.push('<span class="m">Fast</span>');
    parts.push(`<span class="m">${ic(osIcon(node?.os))}${esc(s.node)}</span>`);
    if (task) parts.push(`<span class="m">${ic("tasks")}${esc(task.id)}</span>`);
    if (s.cwd) parts.push(`<span class="m path" title="${esc(s.cwd)}">${esc(s.cwd)}</span>`);
    else if (s.kind === "gui") parts.push(`<span class="m">${ic("app")}Desktop app via GUI2TUI</span>`);
  }
  const meta = $("#s-meta"), metadata = parts.join('<span class="sep">·</span>');
  meta.classList.toggle("task-chat-meta", Boolean(context));
  if (meta.innerHTML !== metadata) meta.innerHTML = metadata;
  const st = activeTaskTimeline() ? "" : r?.state;
  $("#s-state").className = "pill " + (st || ""); $("#s-state").textContent = st ? STATE_LABEL[st] : "";
  renderSessionTaskAgents();
}
function sessionTaskDraft() {
  const task = sessionTask(), member = sessionTaskMember();
  if (!task || !member) return null;
  const group = taskGroupRecord(task.id);
  return {task, member, group, draft: taskGroupDraft(task.id, group, member.id)};
}
function taskMemberSession(member) {
  return state.sessions.find((session) => taskMemberMatches(member, session))
    || {node: member.node, id: member.session, name: member.label, agent: member.agent,
        kind: member.kind, native_chat: member.kind === "gui"};
}
const taskAvatarColors = ["#438164", "#6e5ab9", "#bd694c", "#2e769c", "#9b5976", "#4466b1", "#877042"];
function taskAgentAvatar(member, size = "sm") {
  const agent = agentInfo(member);
  const colorIndex = [...member.id].reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) % taskAvatarColors.length, 0);
  const letter = [...(member.custom_label || "")][0];
  return `<span class="avatar ${size}" aria-hidden="true" style="--c:${taskAvatarColors[colorIndex]}">
    ${letter ? esc(letter.toUpperCase()) : agent.i ? ic(agent.i) : esc(agent.letter)}</span>`;
}
function renderSessionTaskAgents() {
  const task = sessionTask(), menu = $("#s-task-agents"), picker = $("#s-task-agent");
  menu.classList.toggle("hidden", !task);
  const memberCount = (task && taskGroups.get(task.id)?.participants?.length) || 0;
  $("#s-task-recipient").classList.toggle("hidden", !task || state.tab !== "chat" || memberCount < 2);
  const scope = sessionTaskDraft();
  const context = $("#s-task-context");
  const guiding = Boolean(chosenFollowup(sessionFollowup));
  context.parentElement.classList.toggle("hidden", !scope || !!scope.member.isolation_id || state.tab !== "chat" || guiding);
  context.checked = scope?.draft.composerContext === true;
  context.disabled = !scope || Boolean(composerSending || composerTranslating || scope.draft.held || scope.member.delivery);
  const members = task && taskGroups.get(task.id)?.participants;
  const available = (member) => !["offline", "unavailable", "changed"].includes(member.state);
  if (task) {
    const options = `${scope ? "" : `<option value="">${esc(state.cur?.name || "Current chat")}</option>`}`
      + (members || []).map((member) => taskMemberOption(member, !available(member))).join("");
    renderTaskMemberOptions(picker, options, scope?.member.id || "");
    picker.disabled = !(members || []).some((member) => available(member) && member.id !== scope?.member.id);
    $("#s-task-add-agent").disabled = !members;
  }
  const avatar = $("#s-task-recipient-avatar"), markup = scope ? taskAgentAvatar(scope.member, "xs") : "";
  if (avatar.dataset.markup !== markup) { avatar.innerHTML = markup; avatar.dataset.markup = markup; }
  $("#s-task-rename").disabled = !scope;
  $("#s-task-search").classList.toggle("hidden", !scope || !!scope.member.isolation_id || (members?.length || 0) < 2 || state.tab !== "chat");
  $("#s-task-search").disabled = Boolean(composerSending || guiding);
  renderTaskReferenceChips($("#s-task-ref-chips"), scope && state.tab === "chat" ? scope.draft.refs : [], Boolean(composerSending));
}
$("#s-task-agent").onchange = (event) => {
  const task = sessionTask(), member = task && taskGroups.get(task.id)?.participants?.find((item) => item.id === event.target.value);
  if (member && !["offline", "unavailable", "changed"].includes(member.state)) chooseTaskRecipient(member);
};
$("#s-task-context").onchange = (event) => {
  const scope = sessionTaskDraft();
  if (!scope) return;
  scope.draft.composerContext = event.target.checked;
  saveTaskGroupDraft(scope.task.id, scope.member.id, scope.draft);
};
function chooseTaskRecipient(member, resumed = false) {
  const task = sessionTask();
  if (!task) return;
  if (attachmentDialog.open) attachmentDialog.close();
  if (desktopTuiView) clearDesktopTui();
  ++translationTabRevision;
  selectSessionMember(task.id, member);
  state.cur = taskMemberSession(member);
  state.read = null;
  state.btw?.refresh();
  state.nativeChatReady = false;
  state.nativeChatInvalid = false;
  state.nativeChatError = "";
  state.taskChatError = "";
  state.taskChatReady = false;
  state.screenText = "";
  state.scrHash = "";
  state.msgs = null;
  state.lastKey = "";
  state.keysOn = false;
  $("#screen").textContent = "";
  mountTaskTimeline();
  state.taskTimeline.history.setParticipants(taskGroupRecord(task.id).participants);
  $("#s-avatar").style.setProperty("--c", "#4764ca");
  $("#s-avatar").innerHTML = ic("tasks");
  $("#btn-kill").classList.toggle("hidden", !hasTerminal(state.cur));
  if (!resumed && state.tab !== "chat") setTab("chat");
  syncSessionTabs(state.cur);
  renderTaskTimeline(state.taskTimeline, state.taskTimeline.history.snapshot());
  poll();
}
$("#s-task-add-agent").onclick = () => {
  const task = sessionTask();
  if (task) openTaskGroupAgents(task.id, taskGroupRecord(task.id), location.hash);
};
const taskAgentNameDialog = $("#dlg-task-agent-name");
let taskAgentNameEdit = null;
$("#s-task-rename").onclick = () => {
  const scope = sessionTaskDraft();
  if (!scope) return;
  taskAgentNameEdit = {scope, pending: false};
  $("#task-agent-name").value = scope.member.custom_label || "";
  $("#task-agent-name").placeholder = scope.member.default_label || scope.member.label;
  $("#task-agent-name-status").textContent = "Leave blank to use the default name.";
  taskAgentNameDialog.showModal();
};
taskAgentNameDialog.oncancel = (event) => { if (taskAgentNameEdit?.pending) event.preventDefault(); };
taskAgentNameDialog.querySelector("form").onsubmit = async (event) => {
  const edit = taskAgentNameEdit;
  if (event.submitter?.value === "cancel" && !edit?.pending) return;
  event.preventDefault();
  if (!edit || edit.pending) return;
  const {task, member, group} = edit.scope, save = $("#task-agent-save-name");
  save.disabled = edit.pending = true;
  try {
    const data = await send("PATCH", taskGroupPath(task.id, "chats/" + encodeURIComponent(member.id)), {label: $("#task-agent-name").value});
    ++group.revision;
    setTaskGroupParticipants(task.id, group, data.participants);
    group.error = "";
    if (state.taskTimeline?.taskId === task.id) state.taskTimeline.history.setParticipants(group.participants);
    renderSessionTaskAgents();
    renderTaskGroup(task.id, group);
    taskAgentNameDialog.close();
  } catch (error) {
    $("#task-agent-name-status").textContent = error.message;
  } finally {
    save.disabled = edit.pending = false;
  }
};
$("#s-task-search").onclick = () => {
  const scope = sessionTaskDraft(), hash = location.hash;
  if (scope && state.tab === "chat" && !composerSending) {
    openTaskGroupReferences(scope.task.id, scope.group, scope.member.id,
      () => location.hash === hash && state.tab === "chat" && sessionTaskMember()?.id === scope.member.id);
  }
};
$("#s-task-ref-chips").onclick = (event) => {
  const button = event.target.closest("[data-tq-remove]"), scope = sessionTaskDraft();
  if (!button || !scope || composerSending) return;
  scope.draft.refs.splice(Number(button.dataset.tqRemove), 1);
  saveTaskGroupDraft(scope.task.id, scope.member.id, scope.draft);
  renderDesktopComposer();
  $("#s-task-search").focus();
};
function taskChatChanged() {
  if (!state.sessionTaskId) return false;
  const task = sessionTask();
  if (!task || (!state.sessionTaskExplicitMember && (task.assignee_conversation || "") !== state.taskChatConversation)) return true;
  if (state.sessionTaskMemberId) {
    const member = sessionTaskMember();
    return !member || member.state === "changed" || taskMemberHistoryOnly(member);
  }
  return false;
}
function mountTaskTimeline() {
  const task = sessionTask();
  if (!task || state.taskTimeline) return;
  const timeline = {taskId: task.id, hash: location.hash, renderKey: "", loadingEarlier: false};
  timeline.history = new TaskTimeline(task.id, api, (snapshot) => renderTaskTimeline(timeline, snapshot));
  timeline.history.setConnections(state.nodes);
  state.taskTimeline = timeline;
  const key = sharedTaskDraftKey(task.id), migrated = key + ":migrated";
  try {
    if (!sessionStorage.getItem(migrated)) {
      const legacy = readMessageDraft(taskMessageDraftPrefix + JSON.stringify([task.id, state.sessionTaskMemberId]));
      if (legacy && !readMessageDraft(key)) writeMessageDraft(key, legacy);
      sessionStorage.setItem(migrated, "1");
    }
  } catch {}
}
function activeTaskTimeline() {
  const timeline = state.taskTimeline;
  return timeline && timeline.hash === location.hash && state.tab === "chat" && state.cur && sessionTask() ? timeline : null;
}
async function pollTaskTimeline(timeline) {
  timeline.history.setParticipants(taskGroupRecord(timeline.taskId).participants || []);
  renderTaskTimeline(timeline, timeline.history.snapshot());
  state.poll = setTimeout(poll, document.hidden ? 8000 : 1800);
  const snapshot = await timeline.history.poll();
  if (activeTaskTimeline() !== timeline) return false;
  renderTaskTimeline(timeline, snapshot);
  if (snapshot.sources.some(source => source.error)) loadTaskGroup(timeline.taskId);
  return state.taskChatReady;
}
// Antigravity can switch chats within an existing pane via /new or /resume.
// Never combine pages belonging to different native conversations.
function geminiLogChanged(session, result) {
  return session.agent === "agy" && state.read && (state.read.transcript !== result.transcript
    || state.read.messages_revision !== result.messages_revision);
}
async function poll(first) {
  clearTimeout(state.poll);
  const s = state.cur;
  if (!s || !state.route.startsWith("s/")) return;
  const timeline = activeTaskTimeline();
  if (timeline) return pollTaskTimeline(timeline);
  if (taskChatChanged()) {
    if (!pendingTaskRestart(sessionTaskMember())) returnToTask(state.sessionTaskId);
    return false;
  }
  const scope = taskChatParams(s), task = scope.has("task_id"), taskConversation = namedTaskChat(s)?.assignee_conversation || "";
  const native = readsNativeConversation(s), view = native ? "conversation" : "", binding = nativeBinding(s);
  if (native && (state.nativeChatInvalid || !binding)) { invalidateNativeChat(); return false; }
  if (state.sessionReadView !== view) {
    resetChatReader($("#chat"));
    Object.assign(state, {sessionReadView: view, msgs: null, first: 0, total: 0, hasMore: false, loadingEarlier: null, lastKey: "",
      nativeChatReady: false, nativeChatError: ""});
    $("#chat").innerHTML = "";
  }
  const ticket = ++state.sessionReadTicket, hash = location.hash;
  const current = () => ticket === state.sessionReadTicket && location.hash === hash && sameS(s, state.cur) && !activeTaskTimeline()
    && readsNativeConversation() === native && (!native || (!state.nativeChatInvalid && nativeBinding(state.cur) === binding))
    && !taskChatChanged() && (namedTaskChat()?.assignee_conversation || "") === taskConversation
    && taskChatParams(s).toString() === scope.toString();
  let readConfirmed = false;
  try {
    const wantScreen = hasTerminal(s) && (first || state.tab === "screen" || state.msgs === null);
    const q = new URLSearchParams({ screen: wantScreen ? "1" : "0", screen_hash: state.screenText ? state.scrHash : "" });
    if (wantScreen && state.tab === "screen") {
      q.set("ansi", "1");
      if (state.screenText && $("#screen").dataset.ansiHash) q.set("ansi_hash", $("#screen").dataset.ansiHash);
    }
    if (view) { q.set("view", view); q.set("conversation_id", binding); }
    for (const [key, value] of scope) q.set(key, value);
    if (state.msgs) q.set("since", state.total);
    const r = await api(sid(s) + "?" + q);
    if (!current()) return false;
    if (geminiLogChanged(s, r)) {
      resetChatReader($("#chat"));
      Object.assign(state, {msgs: null, first: 0, total: 0, hasMore: false, loadingEarlier: null, lastKey: "", read: null});
      $("#chat").replaceChildren();
      if (r.transcript && Number(q.get("since")) > 0) return poll(true);
    }
    if (s.agent === "agy") s.transcript = r.transcript;
    if (native && r.session?.conversation_id !== binding) { invalidateNativeChat(); return false; }
    if (native) { state.nativeChatReady = true; state.nativeChatError = ""; }
    if (task) { state.taskChatError = ""; state.taskChatReady = true; }
    const k = s.node + "|" + s.id, prev = state.states[k];
    if (r.state) state.states[k] = r.state;
    if (prev !== r.state) renderChrome();
    if (r.messages) {
      if (s.agent === "agy" && !s.isolation_id) {
        const append = state.msgs && r.first === state.total;
        r.gemini_work = mergeGeminiWork(append ? state.read?.gemini_work : [], r, append ? state.first : r.first);
      }
      if (state.msgs && r.first === state.total) state.msgs.push(...r.messages);
      else { state.msgs = r.messages; state.first = r.first; state.hasMore = r.has_more; state.lastKey = ""; }
      state.total = r.total;
    }
    if (r.screen !== null && r.screen !== undefined) { state.screenText = r.screen; state.scrHash = r.screen_hash; }
    if (first && !state.tab) setTab(hasTerminal(s) && r.messages === null ? "screen" : "chat");
    render(r);
    readConfirmed = true;
  } catch (e) {
    if (!current()) return false;
    if (s.agent === "agy" && state.read?.state === "busy") {
      // Keep the verified transcript, but don't present a stale preview as live.
      state.read = {...state.read, draft:"", activity:""};
      $(".live-turn", $("#chat"))?.remove();
      $(".gw-live", $("#chat"))?.classList.remove("gw-live");
      state.lastKey = "";
    }
    if (native) {
      state.nativeChatReady = false;
      state.nativeChatError = e.message;
      renderDesktopComposer();
    }
    if (task) {
      state.taskChatReady = false;
      state.taskChatError = e.message;
      renderDesktopComposer();
      if (state.sessionTaskMemberId) loadTaskGroup(state.sessionTaskId);
    }
    if (first && !state.tab) setTab("chat");
    if (first) toast(e.message, true);
  }
  const liveReply = readConfirmed && state.tab === "chat" && s.agent === "agy" && state.read?.state === "busy";
  if (current()) state.poll = setTimeout(poll, document.hidden ? 8000 : liveReply ? 550 : 1800);
  return readConfirmed;
}
function invalidateNativeChat() {
  state.nativeChatInvalid = true;
  state.nativeChatReady = false;
  state.nativeChatError = "The desktop chat binding changed or cannot be verified. Reopen the session.";
  if (readsNativeConversation()) {
    if (!activeTaskTimeline()) $("#chat").innerHTML = `<div class="blank">${esc(state.nativeChatError)}</div>`;
    renderDesktopComposer();
  }
}
const nearBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 120;
function renderTerminalKeys() {
  const tmux = hasTerminal(state.cur);
  const terminal = tmux && state.tab === "screen";
  const attention = tmux && state.read?.state === "attention";
  const review = attention && state.cur.agent === "agy" && !terminal;
  const visible = tmux && !terminal && !review && (state.keysOn || attention);
  const keys = $("#keys"), toggle = $("#btn-keys");
  $("#session .dock").classList.toggle("hidden", terminal);
  keys.classList.toggle("hidden", !visible);
  const permissions = $("#codex-permissions");
  const canOpen = terminal && state.sessionTaskMemberId && state.cur.agent === "codex" &&
    state.nodes.some(n => n.name === state.cur.node && n.codex_command_requests === true);
  permissions.classList.toggle("hidden", !canOpen);
  permissions.disabled = !canOpen || state.read?.state !== "idle" || !!permissions.dataset.opening;
  keys.classList.toggle("attention", attention);
  toggle.classList.toggle("hidden", !tmux || terminal || review);
  toggle.classList.toggle("on", visible);
  toggle.setAttribute("aria-expanded", String(visible));
}
const hasHanText = (text) => /\p{Script=Han}/u.test(text);
function hasEnglishReply(text) {
  const prose = text.replace(/```[\s\S]*?```|`[^`\n]*`|^\s*>[^\n]*/gm, "");
  const latin = prose.match(/[A-Za-z]{2,}/g)?.join("").length || 0;
  const han = prose.match(/\p{Script=Han}/gu)?.length || 0;
  return latin >= 2 && latin > han * 2;
}
const replyTranslationKey = (message, index) => JSON.stringify([message.taskKey || index, message.role, message.ts, message.text]);
let composerTranslating = false, composerDraftRevision = 0, translationTabRevision = 0, composerRetryTranslation = null;

function chatTranslationKey(session) {
  const identity = nativeBinding(session) || session.transcript || namedTaskChat(session)?.assignee_conversation || session.id;
  return JSON.stringify([session.node, session.kind, identity]);
}
function taskGroupTranslationKey(participant) {
  if (!participant || ["changed", "offline", "unavailable"].includes(participant.state)) return "";
  const live = state.sessions.find((session) => session.node === participant.node && session.id === participant.session);
  return live ? chatTranslationKey(live) : JSON.stringify([participant.node, participant.kind, participant.id]);
}
function chatCanTranslate() {
  return Boolean(translationEnabled() && state.cur && state.route.startsWith("s/") && state.tab === "chat"
    && (hasTerminal(state.cur) || (readsNativeConversation() && nativeBinding(state.cur) && !state.nativeChatInvalid)));
}
function viewedChatTranslation() {
  const timeline = activeTaskTimeline();
  if (timeline ? !translationEnabled() : !chatCanTranslate()) return null;
  const key = timeline ? JSON.stringify(["task-timeline", timeline.taskId]) : chatTranslationKey(state.cur);
  return translationMode(key);
}
function translationMode(key) {
  if (!translationSessions.has(key)) translationSessions.set(key, {original: false, replies: new Map(), latest: "", revision: 0});
  return translationSessions.get(key);
}
async function translatedText(text, target) {
  const result = await post("/api/translate", {text, target});
  if (typeof result?.text !== "string" || !result.text.trim()) throw new Error("Translation did not return any text.");
  return result.text;
}
function desktopTranslationAttemptKey(session, destination, generation, revision, text, references, includeContext) {
  const binding = nativeBinding(session);
  if (session?.desktop_image_upload !== true || !binding) return null;
  return JSON.stringify([session.node, session.id, binding, destination, generation, revision, text, references, includeContext]);
}
async function translateOutgoingText(text, generation, cached) {
  const outgoing = cached ?? await translatedText(text, "en");
  if (translationSettingsRead) await translationSettingsRead;
  if (generation !== translationGeneration || translationSettingsSaving) return null;
  if (!await loadTranslationSettings()) throw new Error("Could not check the current translation settings.");
  return generation === translationGeneration && translationEnabled() ? outgoing : null;
}
function updateLatestReplyTranslation(mode, messages, status) {
  mode.latest = "";
  if (!messages?.length) return;
  const source = {native: readsNativeConversation(), settled: status === "idle"};
  const reply = latestCompletedReply(messages, () => source);
  if (reply && messageTranslationTarget(reply.message) === "zh")
    queueReplyTranslation(mode, reply.message, replyTranslationKey(reply.message, state.first + reply.index));
}
function updateTaskReplyTranslation(mode, snapshot) {
  mode.latest = "";
  const sources = new Map(snapshot.sources.filter((source) => source.loaded && !source.error && !TASK_TIMELINE_UNAVAILABLE.has(source.state))
    .map(({participant, state}) => [participant.id, {native: participant.kind === "gui", settled: state === "idle"}]));
  const reply = latestCompletedReply(snapshot.messages, (message) => sources.get(message.taskParticipant.id));
  if (reply && messageTranslationTarget(reply.message) === "zh") queueReplyTranslation(mode, reply.message, replyTranslationKey(reply.message));
}
function latestCompletedReply(messages, sourceFor) {
  for (let index = messages.length - 1; index >= 0; --index) {
    const message = messages[index], source = sourceFor(message);
    if (!source) continue;
    if (message.role === "assistant" && (message.phase === "final_answer"
        || (!source.native && !message.phase && source.settled))) return {message, index};
    // Terminal logs without final-phase markers need a settled turn boundary.
    if (message.role === "user") source.settled = true;
    else if (message.role === "tool") source.settled = false;
  }
}
function queueReplyTranslation(mode, message, entryKey) {
  mode.latest = entryKey;
  if (mode.replies.has(entryKey)) return;
  requestMessageTranslation(mode, entryKey, message.text, "zh", () => {
    if (viewedChatTranslation() === mode) refreshChatTranslationDisplay();
  });
}
function requestMessageTranslation(mode, entryKey, text, target, refresh, original) {
  const entry = {pending: true, original};
  mode.replies.set(entryKey, entry);
  mode.revision++;
  if (mode.replies.size > 30) {
    const first = [...mode.replies].find(([key, value]) => !value.pending && key !== mode.latest);
    if (first) mode.replies.delete(first[0]);
  }
  translatedText(text, target).then((text) => { entry.text = text; })
    .catch(() => { entry.failed = true; }).finally(() => {
      entry.pending = false;
      mode.revision++;
      refresh();
    });
}
function messageTranslationTarget(message) {
  if (!["assistant", "user"].includes(message.role) || ["commentary", "analysis"].includes(message.phase)
      || typeof message.text !== "string") return null;
  const prose = message.text.replace(/\[image\]|^\[file\][^\n]*$/gm, "").trim();
  if (hasEnglishReply(prose)) return "zh";
  return hasHanText(prose) ? "en" : null;
}
function bindMessageTranslations(container, messages, mode, first, refresh) {
  if (!mode) return;
  $$("[data-message-translation]", container).forEach((button) => {
    button.onclick = () => {
      const index = Number(button.dataset.messageTranslation), message = messages[index];
      const target = message && messageTranslationTarget(message);
      if (!target || !translationEnabled()) return;
      const key = replyTranslationKey(message, first + index), entry = mode.replies.get(key);
      if (entry?.pending) return;
      if (entry?.text) {
        entry.original = !(entry.original ?? mode.original);
        mode.revision++;
      } else requestMessageTranslation(mode, key, message.text, target, refresh, false);
      refresh();
    };
  });
}
function renderChatTranslationControls(mode = viewedChatTranslation()) {
  const original = $("#chat-translation-original");
  original.classList.toggle("hidden", !mode || ![...mode.replies.values()].some((entry) => entry.text));
  original.textContent = mode?.original ? "Show translation" : "Show original";
  const latest = mode?.replies.get(mode.latest);
  $("#chat-translation-status").textContent = composerTranslating && chatCanTranslate() ? "Translating message…"
    : latest?.pending ? "Translating reply…" : latest?.failed ? "Reply translation unavailable." : "";
}
function refreshChatTranslationDisplay() {
  if (state.panel === "history") redrawHistoryTranslation?.();
  renderChatTranslationControls();
  const timeline = activeTaskTimeline();
  if (timeline) { renderTaskTimeline(timeline, timeline.history.snapshot()); return; }
  if (!state.cur || !state.read || !state.route.startsWith("s/")) return;
  state.lastKey = "";
  render(state.read);
}
$("#chat-translation-original").onclick = () => {
  const mode = viewedChatTranslation();
  if (!mode) return;
  mode.original = !mode.original;
  for (const reply of mode.replies.values()) reply.original = undefined;
  mode.revision++;
  refreshChatTranslationDisplay();
};

// Native user-message indices anchor these disclosures. Never insert tool events
// into the messages used for translation, selection, history cursors or approvals.
function geminiWorkBody(work) {
  const status = (value) => {
    const kind = ["done", "failed", "in_progress", "running", "pending"].includes(value) ? value : "unknown";
    const label = {done:"Done", failed:"Failed", in_progress:"In progress", running:"Running", pending:"Pending", unknown:"Status unknown"}[kind];
    return `<span class="gw-state ${kind}" role="img" aria-label="${label}" title="${label}">${kind === "done" ? ic("check") : kind === "failed" ? ic("x") : ""}</span>`;
  };
  const steps = work.steps || [], actions = work.actions || [];
  const plan = steps.length ? `<ol class="gw-plan" aria-label="Plan">${steps.map(step =>
    `<li>${status(step.status)}<span>${esc(step.title)}</span></li>`).join("")}</ol>` : "";
  const rows = actions.map(item => {
    const stamp = taskTimelineTime(item.ts);
    const time = stamp === null ? "" : new Date(stamp).toTimeString().slice(0,8);
    const code = Number.isSafeInteger(item.exit_code) ? `<small>exit ${item.exit_code}</small>` : "";
    return `<li>${status(item.status)}<div>${esc(item.label)}${item.detail ? ` <code>${esc(item.detail)}</code>` : ""}${code}</div><time>${time}</time></li>`;
  }).join("");
  const limit = actions.length < work.count ? `Last ${actions.length} of ${work.count}` : "Actions";
  const secs = Math.floor(work.elapsed_s);
  const elapsed = !Number.isFinite(secs) || secs < 0 ? "" : `${secs >= 60 ? Math.floor(secs / 60) + "m " : ""}${secs % 60}s`;
  return `${plan}<div class="gw-caption">${esc(limit)}<span title="From the request to the last recorded action">${elapsed}</span></div>
    <ol class="gw-actions" aria-label="Tool calls">${rows}</ol>`;
}

function updateGeminiWork(chat, records, member, live = false) {
  const owner = member?.id || "";
  const slots = $$("[data-work-at]", chat).filter(el => el.dataset.workOwner === owner);
  const turns = new Map((Array.isArray(records) ? records : []).map(row => [row.at, row]));
  // A new request can have no calls yet. Never display the previous turn as live.
  const latest = live ? Math.max(-1, ...slots.map(slot => Number(slot.dataset.workAt))) : -1;
  let currentWork = null;
  for (const slot of slots) {
    const work = turns.get(Number(slot.dataset.workAt));
    if (!work || !Number.isSafeInteger(work.count) || !work.count) {
      if (slot.firstChild) slot.replaceChildren();
      continue;
    }
    const key = "gemini:" + work.id;
    let card = slot.firstElementChild;
    if (!card || card.dataset.k !== key) {
      slot.innerHTML = '<details class="tools gemini-work"><summary></summary><div class="gw-body"></div></details>';
      card = slot.firstElementChild;
      card.dataset.k = key;
      card.open = state.openTools.has(key);
    }
    const active = live && work.at === latest;
    if (active) currentWork = work;
    card.classList.toggle("gw-live", active);
    const signature = JSON.stringify([work, member?.handle, member?.role]);
    if (card.workSnapshot === signature) continue;
    card.workSnapshot = signature;
    const steps = work.steps || [], last = work.actions?.at(-1);
    const done = steps.filter(step => step.status === "done").length;
    const current = steps.find(step => step.status === "in_progress")?.title;
    const preview = current || [last?.label, last?.detail].filter(Boolean).join(" ");
    const title = member ? memberDisplay(member) : "Gemini";
    $("summary", card).innerHTML = `${ic("chev","chev")}${ic("gemini")}
      <b>${esc(title)}</b>${steps.length ? `<span>${done}/${steps.length} steps</span>` : ""}
      <span>${work.count} tool call${work.count === 1 ? "" : "s"}</span>
      ${work.failed ? `<span class="gw-failed">${esc(work.failed)} failed</span>` : ""}
      <span class="last">${esc(preview)}</span>`;
    // Avoid materializing hundreds of closed turns. On live updates keep the
    // disclosure itself, its keyboard focus and the reader's action-list position.
    const fill = () => {
      if (!card.open) return;
      const body = $(".gw-body", card), old = $(".gw-actions", body);
      const top = old && old.scrollHeight - old.scrollTop > old.clientHeight + 8 ? old.scrollTop : null;
      body.innerHTML = geminiWorkBody(work);
      const list = $(".gw-actions", body);
      list.scrollTop = top ?? list.scrollHeight;
    };
    card.ontoggle = fill;
    fill();
  }
  return currentWork;
}

// A transient, text-only row. Never add this to history, translations, references or Markdown.
function liveTurn(avatar, member) {
  const owner = member ? ` data-live-member="${esc(member.id)}"` : "";
  const label = member ? memberDisplay(member) : "Gemini";
  return `<div class="turn assistant live-turn"${owner}>${avatar}<div class="body">
    <div class="live-heading"><b>${esc(label)}</b><span>Live</span><time hidden></time></div>
    <div class="live-activity" role="status"></div><div class="md reply-draft" aria-busy="true" hidden></div></div></div>`;
}
function updateLiveTurn(row, page, last, work) {
  const draft = typeof page.draft === "string" && !(last?.role === "assistant" && last.text === page.draft)
    ? page.draft : "";
  // The full card stays at the request. Show the latest action at the end too:
  // other participants may already have moved that request off screen.
  const action = work?.actions?.at(-1);
  const status = action?.status === "failed" ? "Failed" : action?.status === "running" ? "Running" : "";
  const summary = [action?.label, action?.detail].filter(Boolean).join(" ");
  const activity = work
    ? [`${work.count} tool call${work.count === 1 ? "" : "s"}`, summary, status].filter(Boolean).join(" · ")
    : (typeof page.activity === "string" && page.activity) || (draft ? "" : "Working…");
  // Age of the last recorded call, not an assumed command duration.
  const stamp = taskTimelineTime(action?.ts ?? (!work && last?.role === "user" ? last.ts : null));
  const time = $("time", row);
  const age = stamp === null ? -1 : Math.floor((Date.now() - stamp) / 1000);
  const elapsed = age < 60 ? `${age}s` : age < 3600 ? `${Math.floor(age / 60)}m ${age % 60}s`
    : `${Math.floor(age / 3600)}h ${Math.floor(age / 60) % 60}m`;
  const when = age < 0 ? "" : action ? `Last action ${elapsed} ago` : `Requested ${elapsed} ago`;
  if (time.textContent !== when) time.textContent = when;
  time.hidden = !when;
  for (const [selector, text] of [[".live-activity", activity], [".reply-draft", draft]]) {
    const el = $(selector, row);
    if (el.textContent !== text) el.textContent = text;
    if (el.hidden !== !text) el.hidden = !text;
  }
}

// Hold drafts in memory only. Redraws by other agents must not discard a
// selection or turn a pending response back into an enabled button.
const questionDrafts = new Map();
const pendingQuestions = new Set();
function geminiQuestion(page, member = null, taskId = "") {
  const q = page?.question, m = member || state.cur, hash = page?.screen_hash;
  if (page?.state !== "attention" || m?.agent !== "agy" || m.kind !== "tmux"
      || m.isolation_id || page.saved || !/^[a-f0-9]{12}$/.test(hash)
      || page.session?.id !== (member ? m.session : m.id)) return "";
  const direct = !member || (state.sessionTaskMemberId === m.id && activeTaskTimeline());
  const terminal = direct ? '<button class="btn ghost sm" type="button" data-review-terminal>'
    : '<a href="' + sessHash(m.node, m.session, taskId, m.id) + '&tab=screen">';
  if (page.file_picker && !q) {
    return `<div class="typing tp-file-picker" role="status">${taskAgentAvatar(m)}
      <span>${member ? memberMarkup(m) : "Gemini"} · File search is open. Press Esc in Terminal to close it.</span>
      ${terminal}${ic("terminal")}Terminal${direct ? "</button>" : "</a>"}</div>`;
  }
  if (!q?.choices?.length) return "";
  const url = member ? sid({node:m.node, id:m.session}) + "/keys?" + new URLSearchParams({task_id:taskId, participant:m.id})
    : taskChatUrl(m, "/keys");
  const conversation = page.session.conversation;
  let draft = questionDrafts.get(url);
  if (!draft || draft.hash !== hash || draft.conversation !== conversation) {
    const checked = q.choices.map(o => o.checked);
    draft = {hash, conversation, checked, note:"", locked:q.read_only || !conversation?.startsWith("agy:")};
    questionDrafts.set(url, draft);
    if (questionDrafts.size > 80) questionDrafts.delete(questionDrafts.keys().next().value);
  }
  const zh = hasHanText(q.prompt), count = q.number + "/" + q.total;
  const submit = q.number < q.total ? (zh ? "下一题" : "Next") : (zh ? "提交选择" : "Submit");
  const writeIn = q.write_in ? (zh ? "自填答案请打开终端" : "Use Terminal to write in an answer") : "";
  return `<section class="tp-approval tp-question" data-route="${esc(url)}" data-hash="${esc(hash)}">
    <div class="tp-ask-head">${taskAgentAvatar(m)}<strong>${member ? memberMarkup(m) : "Gemini"}</strong>
      <span>${zh ? "多选" : "Select multiple"} · ${esc(count)}</span>
      ${terminal}${ic("terminal")}${zh ? "终端" : "Terminal"}${direct ? "</button>" : "</a>"}</div>
    <fieldset><legend class="tp-ask-prompt">${esc(q.prompt)}</legend>
      ${q.choices.map((o,i) => `<label><input type="checkbox" ${draft.checked[i] ? "checked" : ""}>
        <span>${esc(o.text)}</span></label>`).join("")}
    </fieldset>
    <div class="tp-ask-decide"><span role="status">${esc(draft.note ||
      (draft.locked ? (zh ? "请在终端核对并提交" : "Review in Terminal") : writeIn))}</span>
      <button type="button" class="btn primary sm" data-question-submit disabled>${submit}</button></div>
  </section>`;
}

function bindGeminiQuestions(chat) {
  for (const card of $$(".tp-question", chat)) {
    const {route, hash} = card.dataset, draft = questionDrafts.get(route);
    if (!draft || draft.hash !== hash) continue;
    const current = () => card.isConnected && questionDrafts.get(route) === draft;
    const button = $("[data-question-submit]", card), boxes = $$("input", card);
    const update = () => {
      const disabled = draft.locked || pendingQuestions.has(route);
      $("fieldset", card).disabled = disabled;
      button.disabled = disabled || !draft.checked.some(Boolean);
      if (draft.note) $("[role=status]", card).textContent = draft.note;
    };
    boxes.forEach((box, i) => box.onchange = () => {
      if (!current() || draft.locked) return;
      draft.checked[i] = box.checked;
      update();
    });
    update();
    button.onclick = async () => {
      if (!current() || button.disabled || draft.locked || pendingQuestions.has(route)) return;
      const selection = draft.checked.flatMap((on, i) => on ? [i + 1] : []);
      if (!selection.length) return;
      const zh = hasHanText(button.textContent);
      pendingQuestions.add(route);
      draft.locked = true;
      draft.note = zh ? "正在核对选项…" : "Checking selection…";
      update();
      try {
        const body = {screen_hash:hash, selection};
        if (!route.includes("participant=")) body.conversation = draft.conversation;
        const result = await post(route, body);
        if (!result?.ok) throw new Error("Unconfirmed");
        draft.note = zh ? "已发送选择" : "Selection sent";
      } catch {
        draft.note = zh ? "未确认提交，请在终端核对勾选状态" : "Unconfirmed. Check the selection in Terminal.";
      }
      pendingQuestions.delete(route);
      if (current()) update();
      else bindGeminiQuestions(chat);
    };
  }
}


function render(r) {
  state.read = r; renderMeta(r);
  renderTerminalKeys();
  if (state.tab === "screen") {
    const screen = $("#screen");
    const version = r.ansi_hash || "";
    if (screen.dataset.ansiHash !== version || screen.textContent !== state.screenText) {
      const follow = nearBottom(screen) || !screen.textContent;
      renderTerminalScreen(screen, state.screenText, r.screen_ansi);
      screen.dataset.ansiHash = version;
      if (follow) screen.scrollTop = screen.scrollHeight;
    }
    return;
  }
  if (followupCli(state.cur) || readsNativeConversation() || taskChatParams(state.cur).has("task_id")) renderDesktopComposer();
  const msgs = state.msgs;
  const mode = viewedChatTranslation();
  if (mode) updateLatestReplyTranslation(mode, msgs, r.state);
  renderChatTranslationControls(mode);
  const live = hasTerminal(state.cur) && state.cur.agent === "agy" && !state.cur.isolation_id && r.state === "busy";
  const key = JSON.stringify([state.first, state.total, live ? "" : state.scrHash, r.state, Boolean(msgs), live, (r.question || r.file_picker) && r.screen_hash]);
  const redraw = key !== state.lastKey;
  const chat = $("#chat");
  if (!redraw && !live && !r.gemini_work) return;
  const restore = preserveChat(chat, [[state.cur.id, {...r, messages:msgs, first:state.first}]], !!state.loadingEarlier);
  if (redraw) {
    chat.innerHTML = msgs || live ? (state.hasMore ? `<div class="earlier"><button class="btn ghost xs" id="earlier">Load earlier messages</button></div>` : "")
      + renderMessages(msgs || [], r.state, null, readsNativeConversation(), mode, state.first, live, () => chatFileDir(r.session || state.cur, sessionTask(), state.cur?.node)) : emptyChat(true);
    bindGeminiQuestions(chat);
    if (msgs) bindMessageTranslations(chat, msgs, mode, state.first, refreshChatTranslationDisplay);
    state.lastKey = key;
  }
  const work = state.cur.agent === "agy" && !state.cur.isolation_id && updateGeminiWork(chat, r.gemini_work, null, live);
  if (live) updateLiveTurn($(".live-turn", chat), r, msgs?.at(-1), work);
  restore();
}
function renderTaskTimeline(timeline, snapshot) {
  if (activeTaskTimeline() !== timeline) return;
  if (!timeline.flow) {
    timeline.flow = mountConversationFlow(sessionTask(),timeline);
    timeline.flow.receive(taskGroupRecord(timeline.taskId).flowData || {});
  }
  timeline.flow.update(snapshot);
  const selected = snapshot.sources.find((source) => source.participant.id === state.sessionTaskMemberId);
  state.taskChatReady = Boolean(selected?.loaded && !selected.error && !TASK_TIMELINE_UNAVAILABLE.has(selected.state));
  state.taskChatError = selected?.error || "";
  state.read = selected ? {state: selected.state, file_picker:selected.file_picker} : null;
  if (readsNativeConversation() && state.taskChatReady) {
    const observed = nativeBinding(selected.session), prior = nativeBinding(state.cur);
    const listed = state.sessions.find((session) => taskMemberMatches(selected.participant, session));
    state.nativeChatReady = Boolean(observed && (!prior || observed === prior) && (!listed || observed === nativeBinding(listed)));
    state.nativeChatInvalid = !state.nativeChatReady;
    state.nativeChatError = state.nativeChatInvalid ? "The desktop chat binding changed. Choose the agent again." : "";
    if (state.nativeChatReady && !prior) state.cur = {...state.cur, ...selected.session, node: selected.participant.node};
  } else state.nativeChatReady = false;
  renderMeta(state.read);
  renderDesktopComposer();
  renderTerminalKeys();
  const mode = viewedChatTranslation();
  if (mode) updateTaskReplyTranslation(mode, snapshot);
  renderChatTranslationControls(mode);
  const renderKey = JSON.stringify([snapshot.revision, timeline.loadingEarlier, mode?.revision]);
  const isLive = source => source.loaded && !source.error && source.state === "busy"
    && source.participant.agent === "agy" && !source.participant.isolation_id;
  const refreshWork = () => {
    const rows = $$(".live-turn", chat);
    for (const source of snapshot.sources) {
      const m = source.participant;
      if (m.agent !== "agy" || m.isolation_id) continue;
      const work = updateGeminiWork(chat, source.gemini_work, m, isLive(source));
      const row = rows.find(el => el.dataset.liveMember === m.id);
      if (row && isLive(source)) updateLiveTurn(row, source, source.messages.at(-1), work);
    }
  };
  const chat = $("#chat");
  const restore = preserveChat(chat, snapshot.sources.map(s => [s.participant.id, s]), timeline.loadingEarlier);
  if (timeline.renderKey === renderKey) {
    refreshWork();
    restore();
    return;
  }
  const earlier = snapshot.hasMore ? `<div class="earlier"><button class="btn ghost xs" id="earlier" ${timeline.loadingEarlier ? "disabled" : ""}>${timeline.loadingEarlier ? "Loading…" : "Load earlier messages"}</button></div>` : "";
  const unavailable = snapshot.unavailable.length ? `<p class="small muted task-timeline-status" role="status">History unavailable for ${esc(snapshot.unavailable.map(memberDisplay).join(", "))}.</p>` : "";
  const messages = snapshot.messages.length ? renderMessages(snapshot.messages, null, null, false, mode, 0, false,
    member => chatFileDir(snapshot.sources.find(s => s.participant.id === member.id)?.session || taskMemberSession(member), sessionTask(), member.node))
    : `<p class="small muted task-timeline-status">${snapshot.loading ? "Loading task chat…" : "No messages yet."}</p>`;
  const working = snapshot.sources.filter((source) => !source.error && ["busy", "attention"].includes(source.state)).map(source => {
    const {participant, state: status} = source;
    if (isLive(source)) return liveTurn(taskAgentAvatar(participant), participant);
    return geminiQuestion(source, participant, timeline.taskId) ||
      `<div class="typing">${taskAgentAvatar(participant)}<span>${memberMarkup(participant)} · ${status === "busy" ? "Working…" : "Waiting for input"}</span></div>`;
  }).join("");
  paintTaskRows(chat, earlier + unavailable + messages + working);
  bindGeminiQuestions(chat);
  refreshWork();
  bindMessageTranslations(chat, snapshot.messages, mode, 0, refreshChatTranslationDisplay);
  restore(key => {
    // A replacement page can give the same transcript record a different index.
    const previous = timeline.renderedMessages?.find(message => message.taskKey === key);
    return previous?.ts != null && snapshot.messages.find(message =>
      message.taskParticipant.id === previous.taskParticipant.id && message.ts === previous.ts
        && message.role === previous.role && message.text === previous.text)?.taskKey;
  });
  timeline.renderedMessages = snapshot.messages;
  timeline.renderKey = renderKey;
}

// Keep the disclosure and its scrollable list mounted during concurrent polls.
// The transcript still has one record per call, including its original index.
function paintTaskRows(chat, html) {
  if (!html.includes("<markdown-diagram") && !$(":scope > details[data-call-group], .md-picture, .md-mermaid",chat)) {
    chat.innerHTML = html;
    return;
  }
  const mounted = new Map($$(":scope > [data-task-message]",chat).map(el => [el.dataset.taskMessage,el]));
  const template = document.createElement("template");
  template.innerHTML = html;
  const retained = new Set();
  const incoming = Array.from(template.content.childNodes, row => {
    const prior = mounted.get(row.dataset?.taskMessage);
    // Rendered diagrams have a different DOM from the source template.
    // Preserve the user's source/diagram choice when another agent updates.
    if (row.nodeType === 1 && row.matches(".turn") && row.querySelector("markdown-diagram")) {
      row._diagramMarkup = row.outerHTML;
      if (prior?._diagramMarkup === row._diagramMarkup) {
        retained.add(prior);
        return prior;
      }
    }
    if (!prior) return row;
    if (row.matches(".turn") && row.isEqualNode(prior)) {
      retained.add(prior);
      return prior;
    }
    if (!row.hasAttribute("data-call-group") || prior.dataset.k !== row.dataset.k) return row;
    retained.add(prior);
    for (const sel of [".tool-owner", ".tool-count", ".last"]) {
      const old = $(sel,prior), next = $(sel,row);
      if (old.textContent !== next.textContent) old.textContent = next.textContent;
      if (old.hidden !== next.hidden) old.hidden = next.hidden;
    }
    const list = $("ol",prior), next = $("ol",row);
    const items = Array.from(next.children);
    items.forEach((item,index) => {
      const existing = list.children[index];
      if (!existing) list.append(item);
      else if (existing.textContent !== item.textContent) existing.textContent = item.textContent;
    });
    while (list.children.length > items.length) list.lastElementChild.remove();
    return prior;
  });
  // Leave matched rows in place, even if the surrounding text or live cards change.
  for (const child of Array.from(chat.childNodes)) if (!retained.has(child)) child.remove();
  let cursor = chat.firstChild;
  for (const row of incoming) {
    if (row === cursor) cursor = cursor.nextSibling;
    else chat.insertBefore(row,cursor);
  }
}

function toolRows(messages, start, end, first, several) {
  // A text message ends the block for everyone. Within a block the order is
  // set by each participant's first call, independent of model or display name.
  const groups = new Map();
  for (let i = start; i < end; ++i) {
    const msg = messages[i], id = msg.taskParticipant?.id;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(msg);
  }
  return Array.from(groups.values(), calls => {
    const m = calls[0], member = m.taskParticipant;
    const key = member ? "tools:" + member.session + ":" + m.taskKey : (m.ts || "") + m.text.slice(0,40);
    const attrs = member ? `data-participant="${esc(member.id)}" data-task-message="${esc(m.taskKey)}"`
      : `data-chat-index="${first + start}"`;
    const owner = several && member ? memberDisplay(member) + " ·" : "";
    const count = calls.length + " tool call" + (calls.length === 1 ? "" : "s");
    return `<details class="tools" data-call-group ${attrs} data-k="${esc(key)}" ${state.openTools.has(key) ? "open" : ""}>
      <summary>${ic("chev","chev")}${ic("tool")}
        <span class="tool-owner"${owner ? "" : " hidden"}>${esc(owner)}</span>
        <span class="tool-count">${count}</span><span class="last">${esc(calls.at(-1).text.split("\n")[0])}</span>
      </summary><ol>${calls.map(call => `<li>${esc(call.text)}</li>`).join("")}</ol></details>`;
  }).join("");
}
function emptyChat(noTranscript) {
  const a = agentInfo(state.cur);
  return `<div class="chat-empty"><span class="avatar" style="--c:${a.c}">${a.i ? ic(a.i) : esc(a.letter)}</span><h3>${esc(a.label)}</h3>
    <div>${noTranscript ? "This session has no structured conversation log. The Terminal tab shows it live." : "Send a message to get started."}</div></div>`;
}
function renderMessages(msgs, st, who, native = false, translation = null, first = state.first, partial = false, directory = () => null) {
  if (!msgs.length && !partial && !["busy", "attention", "starting"].includes(st)) return who ? `<div class="empty-w">No messages.</div>` : emptyChat(false);
  const a = agentInfo(who || state.cur), av = `<span class="avatar sm" style="--c:${a.c}">${a.i ? ic(a.i) : esc(a.letter)}</span>`;
  const out = [];
  // Give each group of replies a speaker. A tool call is not a change of speaker.
  const several = new Set(msgs.map((x) => x.taskParticipant?.id).filter(Boolean)).size > 1;
  let lastSpeaker = null;
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i], member = m.taskParticipant;
    const attrs = member ? ` data-participant="${esc(member.id)}" data-task-message="${esc(m.taskKey)}"` : ` data-chat-index="${first + i}"`;
    const showName = member && member.id !== lastSpeaker;
    const name = showName ? `<div class="msg-agent-name" title="${esc([memberDisplay(member),memberTerminal(member),member.node].filter(Boolean).join(" · "))}">${memberMarkup(member)}</div>` : "";
    const prefix = several && member ? `<span>${esc(memberDisplay(member))} ·</span>` : "";
    const sameSource = (other) => other?.taskParticipant?.id === member?.id;
    if (member && m.role === "user" && m.relayLabel) {
      // A reply also appears in the answering agent's transcript. Keep its forwarded copy compact.
      lastSpeaker = null;
      const k = "relay:" + m.taskKey;
      const preview = m.text.split("\n", 1)[0].replace(/^#{1,6}\s+|\*\*|`/g, "");
      out.push(`<details class="tp-exchange"${attrs} data-k="${esc(k)}" ${state.openTools.has(k) ? "open" : ""}>
        <summary>${ic("handoff")}<b>${esc(m.relayLabel)}</b><span>${esc(preview)}</span>${ic("chev")}</summary>
        <div class="md">${md(m.text, directory(member))}</div></details>`);
      // One native turn can contain both the forwarded answer and a user addition.
      // Keep a single timeline anchor and progress slot for that turn.
      if (m.relay_guidance) out.push(`<div class="turn user" data-participant="${esc(member.id)}"><div class="bubble">
        <div class="msg-recipient">To ${esc(memberDisplay(member))}</div><div class="md">${md(m.relay_guidance, directory(member))}</div></div></div>`);
    } else if ((native || member?.kind === "gui") && m.role === "assistant" && m.phase === "commentary") {
      const progress = [m];
      while (msgs[i + 1]?.role === "assistant" && msgs[i + 1].phase === "commentary" && sameSource(msgs[i + 1])) progress.push(msgs[++i]);
      const k = "progress:" + (m.taskKey || (m.ts || "") + m.text.slice(0, 40));
      out.push(`<details class="tools chat-progress"${attrs} data-k="${esc(k)}" ${state.openTools.has(k) ? "open" : ""}><summary>${ic("chev", "chev")}
        ${prefix}
        <span>Progress</span><span class="last">${esc(progress.at(-1).text.split("\n")[0])}</span></summary>
        <div class="progress-notes">${progress.map((note) => `<div class="md">${md(note.text, directory(member))}</div>`).join("")}</div></details>`);
    } else if (m.role === "tool") {
      const start = i;
      while (msgs[i+1]?.role === "tool") ++i;
      out.push(toolRows(msgs, start, i+1, first, several));
    } else {
      const target = translation && messageTranslationTarget(m);
      const entry = target && translation.replies.get(replyTranslationKey(m, first + i));
      const translated = entry?.text && !(entry.original ?? translation.original);
      const label = entry?.pending ? "Translating…" : translated ? "Show original"
        : entry?.text ? "Show translation" : entry?.failed ? "Retry translation" : "Translate";
      const action = target ? `<button type="button" class="btn ghost xs message-translation" data-message-translation="${i}"${entry?.pending ? " disabled" : ""}>${label}</button>` : "";
      const original = m.role === "user" ? m.text.replace(/\n*\[AIHub memory\][^\n]*/g, "") : m.text;
      const content = md(translated ? entry.text : original, directory(member), m.role === "assistant" ? m.chat_images : null);
      const body = `<div class="md">${content}</div>${action}`;
      if (m.role === "user") out.push(`<div class="turn user"${attrs}><div class="bubble">
        ${several && showName ? `<div class="msg-recipient">To ${esc(memberDisplay(member))}</div>` : ""}${body}</div></div>`);
      else if (member) out.push(`<div class="turn assistant"${attrs}>${taskAgentAvatar(member)}<div class="body">${name}${body}</div></div>`);
      else out.push(`<div class="turn assistant"${attrs}>${av}<div class="body md">${content}${action}</div></div>`);
      lastSpeaker = m.role === "user" ? null : member?.id;
    }
    const source = member || who || state.cur;
    if (m.role === "user" && (source?.agent || source) === "agy" && !source.isolation_id) {
      const index = m.taskIndex ?? first + i;
      out.push(`<div data-work-at="${esc(index)}" data-work-owner="${esc(member?.id)}"></div>`);
    }
  }
  if (partial) out.push(liveTurn(av));
  else if (st === "busy" && (native || msgs.at(-1)?.role !== "assistant")) out.push(`<div class="typing">${av}<span class="dots"><span></span><span></span><span></span></span>Working…</div>`);
  if (!who && state.cur?.agent === "agy" && ["starting", "attention"].includes(st)) {
    const card = st === "attention" && geminiQuestion(state.read);
    if (card) return out.join("") + card;
    const hint = st === "starting" ? "Starting Gemini…" : "Gemini needs your input.";
    out.push(`<div class="typing">${av}<span>${hint}</span><button class="btn soft sm" type="button" data-review-terminal>${ic("terminal")}View terminal</button></div>`);
  } else if (st === "attention") out.push(`<div class="typing">${av}<span>The agent is asking something. Check the Terminal tab or use the keys below.</span></div>`);
  return out.join("");
}
async function loadEarlier() {
  const timeline = activeTaskTimeline();
  if (timeline) {
    if (timeline.loadingEarlier || !timeline.history.snapshot().hasMore) return;
    timeline.loadingEarlier = true;
    renderTaskTimeline(timeline, timeline.history.snapshot());
    try { await timeline.history.earlier(); }
    finally {
      timeline.loadingEarlier = false;
      renderTaskTimeline(timeline, timeline.history.snapshot());
    }
    return;
  }
  const s = state.cur; if (!s || taskChatChanged() || !state.hasMore || state.loadingEarlier) return;
  const load = {hash: location.hash, view: state.sessionReadView, before: state.first};
  const binding = nativeBinding(s), task = namedTaskChat(s), scope = taskChatParams(s).toString();
  state.loadingEarlier = load;
  try {
    const q = taskChatParams(s, new URLSearchParams({screen: "0", before: load.before, limit: "150"}));
    if (load.view) { q.set("view", load.view); q.set("conversation_id", binding); }
    const r = await api(sid(s) + "?" + q);
    if (state.loadingEarlier !== load || location.hash !== load.hash || !sameS(s, state.cur)
        || state.sessionReadView !== load.view || (load.view === "conversation") !== readsNativeConversation()
        || taskChatChanged() || taskChatParams(s).toString() !== scope || task?.assignee_conversation !== namedTaskChat()?.assignee_conversation
        || state.first !== load.before || !r.messages || geminiLogChanged(s, r)) return;
    if (load.view && (state.nativeChatInvalid || r.session?.conversation_id !== binding)) { invalidateNativeChat(); return; }
    if (s.agent === "agy" && !s.isolation_id)
      state.read.gemini_work = mergeGeminiWork(state.read.gemini_work, r, r.first);
    state.msgs = [...r.messages, ...state.msgs]; state.first = r.first; state.hasMore = r.has_more; state.lastKey = "";
    render(state.read);
  } catch (e) { if (state.loadingEarlier === load && location.hash === load.hash) toast(e.message, true); }
  finally { if (state.loadingEarlier === load) state.loadingEarlier = null; }
}
$("#chat").addEventListener("click", (e) => {
  if (e.target.id === "earlier") loadEarlier();
  if (e.target.closest("[data-review-terminal]")) {
    if (state.sessionTaskId) setTab("screen");
    else location.hash = sessHash(state.cur.node, state.cur.id);
  }
});
$("#chat").addEventListener("scroll", () => { if ($("#chat").scrollTop < 60) loadEarlier(); });
$("#chat").addEventListener("toggle", (e) => { const d = e.target; if (!d.matches?.("details.tools")) return; d.open ? state.openTools.add(d.dataset.k) : state.openTools.delete(d.dataset.k); }, true);
document.addEventListener("click", async (e) => {  // code-block Copy buttons in any chat (session and task pages)
  const b = e.target.closest("[data-copy]"); if (!b) return;
  await copyText(b.closest(".code").querySelector("code").textContent);
});
function setTab(t, remember = false, retryOpenConflict = false) {
  if (!state.cur || !canShowSessionTab(state.cur, t)) return;
  if (remember && !sessionTask()) {
    try { sessionStorage.setItem(sessionTabKey(state.cur), t); } catch {}
  }
  const was = state.tab; state.tab = t;
  if (t !== "chat" && state.taskTimeline?.flow) {
    state.taskTimeline.flow.dispose();
    state.taskTimeline.flow = null;
  }
  if (was === "screen" && t !== "screen") {
    terminalInput.reset();
    state.lastKey = "";
  }
  if (was !== t) resetChatReader($("#chat"));
  if (was !== t) ++translationTabRevision;
  if (was !== t && desktopTuiView) cancelDesktopSubmission(desktopTuiView);
  if (was && was !== t && (state.taskTimeline || t === "screen" || readsNativeConversation(state.cur, was) !== readsNativeConversation(state.cur, t)))
    setTimeout(poll, 0);
  $$("#tabs button").forEach((b) => {
    const selected = b.dataset.tab === t;
    b.classList.toggle("on", selected);
    b.setAttribute("aria-pressed", String(selected));
  });
  $("#chat").classList.toggle("hidden", t !== "chat");
  $("#screen-wrap").classList.toggle("hidden", t !== "screen");
  $("#session").classList.toggle("chatgpt-session", t === "chatgpt");
  renderTerminalKeys();
  syncSessionTabs(state.cur, retryOpenConflict);
  renderSessionTaskAgents();
  renderChatTranslationControls();
  const timeline = activeTaskTimeline();
  if (timeline && was && was !== t) {
    timeline.renderKey = "";
    renderTaskTimeline(timeline, timeline.history.snapshot());
  }
  if (was !== t && mappedDesktopView()) queueDesktopDraft(desktopTuiView);
  if (t === "tui" || t === "chatgpt") return;
  if (was !== t) {
    const el = t === "chat" ? $("#chat") : $("#screen");
    el.scrollTop = el.scrollHeight;
  }
  if (t === "screen" && matchMedia("(pointer:fine)").matches) terminalInput.focus();
}
$$("#tabs button").forEach((b) => (b.onclick = () => {
  setTab(b.dataset.tab, true);
  if (usesNativeDesktop()) desktopTuiTerminal?.terminal?.focus();
}));
$("#back").onclick = () => {
  const task = sessionTask();
  if (task) location.hash = taskDetailHash(task.id);
  else if (history.length > 1) history.back();
  else location.hash = "agents";
};
$("#btn-keys").onclick = () => {
  state.keysOn = !state.keysOn;
  renderTerminalKeys();
};
$("#codex-permissions").onclick = async (e) => {
  const button = e.currentTarget;
  if (button.disabled || !state.cur || taskChatChanged()) return;
  button.dataset.opening = "1";
  button.disabled = true;
  try {
    await post(taskChatUrl(state.cur, "/keys"), {codex_permissions: true});
  } catch (error) { toast(error.message, true); }
  finally {
    delete button.dataset.opening;
    setTimeout(poll, 300);
  }
};
$("#keys").onclick = async (e) => {
  const key = e.target.closest("[data-k]")?.dataset.k;
  if (!key || !state.cur || state.tab === "screen" || taskChatChanged()) return;
  try { await post(taskChatUrl(state.cur, "/keys"), { keys: [key] }); setTimeout(poll, 300); }
  catch (error) { toast(error.message, true); }
};
$("#btn-kill").onclick = async () => {
  if (!state.cur || taskChatChanged()) return;
  const hash = location.hash, target = taskChatUrl(state.cur, "/kill");
  if (!confirm(`Close ${state.cur.name}? The agent running in that tmux pane will be stopped.`)) return;
  try { await post(target, {}); toast("Session closed"); if (location.hash === hash) location.hash = "agents"; refresh(); } catch (e) { toast(e.message, true); }
};
$("#btn-handoff").onclick = async () => {
  await refresh().catch(() => {});
  const pick = (node) => { const items = agentTargets(node, state.cur); choices($("#ho-target"), items, items[0]?.value); };
  choices($("#ho-node"), state.nodes.map(nodeChoice), state.cur.node, pick); pick(state.cur.node);
  const linked = state.tasks.find((t) => t.assignee_session === state.cur.id && t.assignee_node === state.cur.node && t.status !== "done");
  $("#ho-task").innerHTML = `<option value="">None</option>` + state.tasks.filter((t) => t.status !== "done").map((t) => `<option value="${esc(t.id)}" ${linked?.id === t.id ? "selected" : ""}>${esc(t.id)} · ${esc(t.title)}</option>`).join("");
  $("#dlg-handoff").showModal();
};
$("#dlg-handoff").onclose = async () => {
  if ($("#dlg-handoff").returnValue !== "ok") return;
  const t = $("#ho-target").dataset.v; if (!t) return;
  const body = { src_node: state.cur.node, src_session: state.cur.id, dst_node: $("#ho-node").dataset.v, note: $("#ho-note").value, task: $("#ho-task").value };
  if (t.startsWith("new:")) body.preset = t.slice(4); else body.dst_session = t.slice(2);
  try {
    toast("Handing off…");
    const r = await post("/api/handoff", body);
    $("#ho-note").value = ""; toast(`Handoff saved to ${r.handoff}`);
    await refresh(); location.hash = sessHash(r.target.node, r.target.id || r.target.session);
  } catch (e) { toast(e.message, true); }
};

/* composer */
const input = $("#input");
input.insertAdjacentHTML("afterend", followupRow("s-followup"));
const sessionFollowup = $("#s-followup");
sessionFollowup.onchange = renderDesktopComposer;
const sessionImageNotice = document.createElement("div");
sessionImageNotice.className = "small muted hidden";
sessionImageNotice.textContent = isolatedImageNotice;
$("#chips").after(sessionImageNotice);
const taskChatSendNotice = document.createElement("div");
taskChatSendNotice.id = "task-chat-send-notice";
taskChatSendNotice.className = "small task-group-error hidden";
taskChatSendNotice.setAttribute("role", "status");
input.after(taskChatSendNotice);
const grow = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, innerHeight * 0.38) + "px"; };
const sendHint = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ Enter to send" : "Ctrl + Enter to send";
const messageDrafts = new Map();
const taskMessageDraftPrefix = "aihub.task-chat-draft:";
const sharedTaskDraftKey = (id) => taskMessageDraftPrefix + JSON.stringify([id, "shared"]);
const nativeMessageDraftKey = (s) => JSON.stringify(["native-chat", s.node, s.id, nativeBinding(s)]);
const draftKey = (s) => {
  if (state.taskTimeline) return sharedTaskDraftKey(state.taskTimeline.taskId);
  const member = sessionTaskMember(s);
  if (member && sessionTask(s)) return taskMessageDraftPrefix + JSON.stringify([state.sessionTaskId, member.id]);
  if (s.native_chat) return nativeMessageDraftKey(s);
  const task = namedTaskChat(s);
  return task ? JSON.stringify(["task-chat", task.id, s.node, task.assignee_conversation]) : sessionTabKey(s);
};
function readMessageDraft(key) {
  if (messageDrafts.has(key)) return messageDrafts.get(key);
  try { return key.startsWith(taskMessageDraftPrefix) ? sessionStorage.getItem(key) || "" : ""; } catch { return ""; }
}
function writeMessageDraft(key, text) {
  messageDrafts.set(key, text);
  if (!key.startsWith(taskMessageDraftPrefix)) return;
  try { if (text) sessionStorage.setItem(key, text); else sessionStorage.removeItem(key); } catch {}
}
let messageDraftKey = null;
let desktopComposition = null;
const nativeSendHolds = new Set(), reviewedNativeSends = new Set();
const desktopSendRecovery = new Map();
const reopenDesktopInput = document.createElement("button");
reopenDesktopInput.type = "button";
reopenDesktopInput.className = "btn ghost xs hidden";
reopenDesktopInput.id = "reopen-desktop-input";
$("#c-hint").after(reopenDesktopInput);
const nativeChatCheck = document.createElement("button");
nativeChatCheck.type = "button";
nativeChatCheck.className = "btn ghost xs hidden";
nativeChatCheck.id = "native-chat-check";
$("#c-hint").after(nativeChatCheck);
let checkingNativeSend = false;
const nativeHoldKey = (s) => "aihub.native-send:" + nativeMessageDraftKey(s);
function nativeSendHeld(key) {
  try { return nativeSendHolds.has(key) || sessionStorage.getItem(key) === "1"; }
  catch { return nativeSendHolds.has(key); }
}
function recordNativeSendHold(key, held) {
  reviewedNativeSends.delete(key);
  if (held) nativeSendHolds.add(key);
  else nativeSendHolds.delete(key);
  try { if (held) sessionStorage.setItem(key, "1"); else sessionStorage.removeItem(key); } catch {}
}
reopenDesktopInput.onclick = async () => {
  const session = state.cur;
  if (!readsNativeConversation(session) || !session.desktop_reopen || state.nativeChatInvalid
      || composerSending || composerTranslating || !nativeBinding(session) || nativeChatWaiting()) return;
  const key = desktopReopenKey(session), hold = nativeHoldKey(session);
  if (!desktopSendRecovery.has(hold) || state.desktopReopens.has(key)) return;
  state.desktopReopens.add(key);
  renderDesktopComposer();
  try {
    const result = await reopenWindowsChat(session);
    if (result.status === "ready") desktopSendRecovery.delete(hold);
    toast(result.detail, result.status !== "ready");
    if (sameS(state.cur, session) && nativeHoldKey(state.cur) === hold) await poll(true);
  } catch (error) {
    toast(error.message, true);
  } finally {
    state.desktopReopens.delete(key);
    renderDesktopComposer();
  }
};
nativeChatCheck.onclick = async () => {
  if (!readsNativeConversation() || state.nativeChatInvalid || composerSending || checkingNativeSend) return;
  const key = nativeHoldKey(state.cur);
  if (!nativeSendHeld(key)) return;
  if (reviewedNativeSends.has(key)) recordNativeSendHold(key, false);
  else {
    checkingNativeSend = true;
    renderDesktopComposer();
    try {
      if (await poll(true) && readsNativeConversation() && nativeHoldKey(state.cur) === key)
        reviewedNativeSends.add(key);
    } finally { checkingNativeSend = false; }
  }
  renderDesktopComposer();
};

function renderDesktopComposer() {
  const view = mappedDesktopView();
  const desktop = usesDesktopComposer();
  const key = !desktop && state.cur ? draftKey(state.cur) : null;
  if (messageDraftKey !== key) {
    if (messageDraftKey) writeMessageDraft(messageDraftKey, input.value);
    messageDraftKey = key;
    input.value = key ? readMessageDraft(key) : "";
    grow();
  }
  if (view && desktopComposition?.view !== view) {
    const text = view.edit?.text ?? editorText(view);
    if (input.value !== text) { input.value = text; grow(); }
  }
  input.readOnly = Boolean(desktop && (!view?.available || !view.canEdit || view.sending));
  input.placeholder = desktop ? "Edit the desktop chat draft…" : "Message the agent…";
  input.setAttribute("aria-label", desktop ? "Desktop chat draft" : "Message");
  const sendButton = $("#send");
  const native = readsNativeConversation(), holdKey = native ? nativeHoldKey(state.cur) : "";
  const nativeHeld = native && nativeSendHeld(holdKey);
  const reopening = native && state.desktopReopens.has(desktopReopenKey(state.cur));
  const recovery = native && !state.nativeChatInvalid && desktopSendRecovery.get(holdKey);
  const nativeBlocked = native && (!state.nativeChatReady || nativeChatWaiting() || nativeHeld || reopening);
  const scope = desktop ? null : sessionTaskDraft(), delivery = scope?.member.delivery?.state;
  const unconfirmed = scope && !composerSending && (scope.draft.held || delivery === "unknown");
  const cli = followupCli(state.cur);
  const followupSource = state.sessionTaskId ? scope?.member : state.read?.followup_chat ? state.read : null;
  const issue = followupIssue(input.value, scope?.draft.refs.length, state.cur, state.files, sessionIsolation());
  const mode = renderFollowup(sessionFollowup, cli && state.read?.state === "busy" ? followupSource : null,
    cli && JSON.stringify([key, scope?.member.id, state.cur.node, state.cur.id]),
    Boolean(composerSending || composerTranslating || delivery || unconfirmed), issue, Boolean(input.value || state.files.length),
    state.read?.state === "idle" && (!scope || scope.member.state === "idle"));
  const cliBlocked = cli && (sessionFollowup.hasAttribute("data-held") || !state.read || ["starting", "attention"].includes(state.read.state)
    || (state.read.state === "busy" && !mode) || (scope?.member.state === "busy" && !mode));
  const sendNotice = scope?.draft.error && !unconfirmed && !composerSending && !composerTranslating
    ? scope.draft.notice : "";
  if (taskChatSendNotice.textContent !== sendNotice) taskChatSendNotice.textContent = sendNotice;
  taskChatSendNotice.classList.toggle("hidden", !sendNotice);
  const groupHint = scope && (scope.group.error || (unconfirmed ? "Delivery unconfirmed. Check the original agent chat."
    : delivery === "pending" || composerSending ? "Sending…"
      : ["offline", "unavailable", "changed", "reserved", "starting", "attention"].includes(scope.member.state) ? TASK_GROUP_STATE[scope.member.state]
        : !state.taskChatReady ? "Checking the task chat…"
        : !mode && ["busy", "attention"].includes(state.read?.state) ? STATE_LABEL[state.read.state] : ""));
  const original = originalSession(state.cur, sessionIsolation()), picking = selectingOriginals(input);
  const wrongRecipient = originalMismatch(state.files, original);
  const attachmentsBlocked = state.files.length && (wrongRecipient || !canAttachFiles()
    || (canAttachDesktopImages() && state.files.some((file) => !isDesktopImage(file))));
  const uploadsPending = state.files.some((file) => !attachmentReady(file));
  const taskBlocked = taskChatChanged() || state.taskChatError || groupHint || attachmentsBlocked;
  const recover = $("#s-task-recover");
  recover.classList.toggle("hidden", !unconfirmed);
  if (unconfirmed) recover.href = taskDetailHash(scope.task.id);
  const reviewed = nativeHeld && reviewedNativeSends.has(holdKey);
  nativeChatCheck.classList.toggle("hidden", !nativeHeld);
  nativeChatCheck.disabled = Boolean(state.nativeChatInvalid || composerSending || checkingNativeSend);
  nativeChatCheck.textContent = reviewed ? "Unlock Send" : checkingNativeSend ? "Checking…" : "Check original chat";
  reopenDesktopInput.classList.toggle("hidden", !(recovery && state.cur.desktop_reopen));
  reopenDesktopInput.disabled = Boolean(reopening || composerSending || composerTranslating || nativeChatWaiting());
  reopenDesktopInput.textContent = reopening ? "Reopening…" : "Reopen on Windows";
  sendButton.title = mode === "queue" ? "Queue for the next turn" : mode === "steer" ? "Steer the current turn"
    : scope ? `Send to ${memberDisplay(scope.member)}` : desktop ? "Send to the desktop chat" : nativeBlocked ? "The agent cannot receive a new message yet" : "Send";
  sendButton.setAttribute("aria-label", sendButton.title);
  const writingDraft = view && desktopTuiOperation?.kind === "draft"
    && sameS(desktopTuiOperation.session, view.session);
  const waitingForSend = view?.canEdit && !view.edit && !view.review && Boolean(editorText(view).trim());
  sendButton.disabled = Boolean(composerSending || composerTranslating || nativeBlocked || cliBlocked || (mode && (issue || (!input.value.trim() && !state.files.length)))
    || taskBlocked || picking || uploadsPending || (desktopTuiOperation && !writingDraft) || (desktop &&
    (!view?.available || !view.canEdit || !view.viewId || !input.value.trim() || view.sending || hasDraftConflict(view)
      || waitingForSend || desktopTuiTerminal?.terminal?.inputPending)));
  const attach = $("#composer-attach");
  attach.classList.toggle("hidden", !canAttachFiles());
  attach.disabled = picking;
  attach.title = original ? originalPickerHint : sessionImagesOnly() ? "Attach images" : "Attach files or images";
  attach.setAttribute("aria-label", attach.title);
  sessionImageNotice.classList.toggle("hidden", !(mode && sessionIsolation() && sessionImagesOnly()));
  $("#chips").classList.toggle("hidden", !canAttachFiles() && !attachmentsBlocked);
  $("#session").classList.toggle("native-chat-waiting", nativeBlocked || Boolean(taskBlocked || cliBlocked));
  let nativeHint = !cliBlocked ? sendHint : state.read?.file_picker ? "File search is open in Terminal."
    : state.read?.state === "attention" ? "Review the prompt in Terminal."
    : state.read?.state === "busy" || scope?.member.state === "busy" ? "Wait for the current turn to finish." : "Checking the terminal…";
  if (native) {
    if (state.nativeChatError) nativeHint = state.nativeChatError;
    else if (nativeHeld && !composerSending) nativeHint = reviewed ? "Review the messages above, then unlock Send." : "Previous send unconfirmed. Check the original chat before sending again.";
    else if (!state.nativeChatReady) nativeHint = "Checking the desktop chat…";
    else if (nativeChatWaiting()) nativeHint = state.read?.state === "attention" ? "Check the desktop chat for input." : "Agent working. You can edit your draft.";
    else if (recovery) nativeHint = recovery === "image" && state.files.length
      ? "Image not sent. Remove it to send text only, or reopen the desktop chat." : "The desktop input needs attention.";
  }
  const attachmentHint = wrongRecipient ? originalRecipientHint : canAttachDesktopImages() ? "Remove files other than local PNG, JPEG, WebP, or GIF images."
    : "This recipient accepts text only. Remove attachments to send.";
  const uploadHint = state.files.some((file) => composerUploads.get(file)?.error)
    ? "Resume or remove interrupted uploads." : "Waiting for attachments to upload…";
  const hint = !desktop ? state.taskChatError || groupHint || (attachmentsBlocked ? attachmentHint : picking ? "Checking local files…" : uploadsPending ? uploadHint : nativeHint) : !view?.available ? "Waiting for the desktop draft connection…"
    : view.sending ? "Sending to the desktop…"
    : hasDraftConflict(view) ? "Compare with the desktop draft above"
    : desktopTuiOperation?.kind === "draft" ? "Syncing draft to the desktop…"
    : view.bindingWarning || view.readError || (!view.canEdit ? "Waiting for the desktop chat input…"
      : view.edit ? "Draft changes will sync to the desktop"
      : waitingForSend ? "Draft synced · Waiting for desktop Send" : "Desktop draft · " + sendHint);
  if ($("#c-hint").textContent !== hint) $("#c-hint").textContent = hint;
  if (hasTerminal(state.cur) && sideCommand(input.value)) {
    sendButton.disabled = Boolean(composerSending || composerTranslating || picking);
    sendButton.title = "Ask a side question";
    sendButton.setAttribute("aria-label", sendButton.title);
    $("#c-hint").textContent = "Side question";
  }
  state.btw?.refresh();
  renderSessionTaskAgents();
  renderChatTranslationControls();
}
$("#s-task-recover").onclick = () => {
  const scope = sessionTaskDraft();
  if (scope) selectTaskGroupChat(scope.task.id, scope.group, scope.member.id);
};

function queueDesktopDraft(view) {
  clearTimeout(view.draftTimer);
  view.draftTimer = null;
  if (!view.edit || !view.canEdit || !view.viewId || hasDraftConflict(view)
      || view.sending || desktopComposition?.view === view) return;
  view.draftTimer = setTimeout(() => {
    view.draftTimer = null;
    if (mappedDesktopView() === view && !document.hidden && !desktopTuiRead && !view.sending
        && view.edit && view.viewId && !hasDraftConflict(view)) {
      updateDesktopDraft(view, "draft", {draft: view.edit.text, view_id: view.viewId});
    }
  }, 500);
}

function editMappedDesktopDraft(view, base = view?.edit?.base ?? view?.draft) {
  if (!view?.canEdit || view.sending) return;
  const text = input.value;
  const writing = sameS(desktopTuiOperation?.session, view.session);
  view.edit = !writing && !view.recovery && text === editorText(view)
    ? null : {text, base};
  queueDesktopDraft(view);
  renderDesktopTui();
}

async function submitMappedDesktopDraft(view) {
  const text = input.value;
  if ($("#send").disabled || !text.trim() || desktopComposition?.view === view) return;
  clearTimeout(view.draftTimer);
  view.draftTimer = null;
  const submission = {};
  view.sending = submission;
  renderDesktopTui();
  try {
    if (desktopTuiOperation) await desktopTuiOperation.done;
    if (desktopTuiRead) await desktopTuiRead.done;
    if (view.sending !== submission || mappedDesktopView() !== view || hasDraftConflict(view)) return;
    if (!view.canEdit || !view.viewId) return toast("Refresh the desktop draft before sending.", true);
    if (view.edit && !await updateDesktopDraft(view, "draft", {draft: text, view_id: view.viewId})) return;
    if (!view.review && view.sending === submission && mappedDesktopView() === view) await reviewDesktopDraft();
    if (view.sending !== submission || mappedDesktopView() !== view) return;
    if (view.edit || editorText(view) !== text) {
      return toast("Could not verify that draft for sending. Check the desktop draft.", true);
    }
    if (!view.review) return toast("Draft synced. Send is currently unavailable in the desktop chat.", true);
    await updateDesktopDraft(view, "submit", view.review);
  } finally {
    if (view.sending === submission) view.sending = false;
    renderDesktopTui();
  }
}

input.oninput = (event) => {
  ++composerDraftRevision;
  grow();
  if (messageDraftKey?.startsWith(taskMessageDraftPrefix)) writeMessageDraft(messageDraftKey, input.value);
  const scope = !usesDesktopComposer() && sessionTaskDraft();
  if (scope?.draft.error && !scope.draft.held) {
    Object.assign(scope.draft, {notice: "", error: false});
    renderDesktopComposer();
  } else if (hasTerminal(state.cur) || chosenFollowup(sessionFollowup)) renderDesktopComposer();
  if (!event.isComposing && !desktopComposition) editMappedDesktopDraft(mappedDesktopView());
};
input.addEventListener("compositionstart", () => {
  const view = mappedDesktopView();
  if (!view) return;
  desktopComposition = {view, base: view.edit?.base ?? view.draft};
  clearTimeout(view.draftTimer);
  view.draftTimer = null;
});
input.addEventListener("compositionend", () => {
  const composition = desktopComposition;
  desktopComposition = null;
  if (composition?.view === mappedDesktopView()) editMappedDesktopDraft(composition.view, composition.base);
});
input.onkeydown = (e) => {
  if (!e.isComposing && e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
};
const composerUploads = new WeakMap();
const uploadChunkSize = 1024 * 1024;
const attachmentReady = (file) => Boolean(file instanceof LocalOriginal || file.workspacePath || composerUploads.get(file)?.complete);
function uploadChipStatus(upload) {
  if (upload.complete) return "Ready";
  const percent = Math.min(99, Math.floor(100 * upload.offset / Math.max(1, upload.size)));
  return upload.error ? `Upload interrupted · ${percent}%` : `Uploading · ${percent}%`;
}
function updateUploadChip(upload) {
  const chip = $(`[data-chat-upload="${upload.id}"]`, $("#chips"));
  if (!chip) return;
  const status = $(".chip-source", chip);
  status.textContent = uploadChipStatus(upload);
  status.title = upload.error || (upload.complete ? "The receiving node will download this file and add its local path when you send." : "");
  $("[data-upload-resume]", chip).classList.toggle("hidden", !upload.error);
}
async function uploadComposerFile(file) {
  const upload = composerUploads.get(file);
  if (!upload || upload.request || upload.complete || !state.files.includes(file)) return;
  const request = upload.request = new AbortController();
  upload.error = "";
  updateUploadChip(upload);
  renderDesktopComposer();
  const active = () => !request.signal.aborted && state.files.includes(file) && composerUploads.get(file) === upload;
  const path = `/api/chat-uploads/${upload.id}`;
  const requestOptions = () => ({signal: AbortSignal.any([request.signal, AbortSignal.timeout(60_000)])});
  function progress(result) {
    if (result?.id !== upload.id || result.size !== upload.size || typeof result.complete !== "boolean"
        || !Number.isSafeInteger(result.offset) || result.offset < 0 || result.offset > upload.size
        || (result.complete && result.offset !== upload.size)) throw new Error("Invalid upload progress.");
    upload.offset = result.offset;
    upload.complete = result.complete;
    updateUploadChip(upload);
  }
  try {
    // Starting an existing ID returns its confirmed offset, including after a lost response.
    progress(await api("/api/chat-uploads", {
      ...requestOptions(), method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({id: upload.id, name: file.name, size: upload.size}),
    }));
    while (active() && !upload.complete) {
      const offset = upload.offset;
      progress(await api(`${path}?offset=${offset}`, {
        ...requestOptions(), method: "PATCH", headers: {"Content-Type": "application/octet-stream"},
        body: file.slice(offset, offset + uploadChunkSize),
      }));
      if (!upload.complete && upload.offset <= offset) throw new Error("The upload did not advance.");
    }
  } catch (error) {
    if (active()) {
      // The Hub may have accepted the chunk before the response was lost.
      try { progress(await api(path, requestOptions())); } catch {}
      if (!upload.complete) upload.error = error.message;
    }
  } finally {
    upload.request = null;
    if (active()) {
      updateUploadChip(upload);
      renderDesktopComposer();
    }
  }
}
function addFiles(list) {
  const issue = chosenFollowup(sessionFollowup) && followupIssue("", false, state.cur, [...list], sessionIsolation());
  if (issue) return toast(issue, true);
  if (!canAttachFiles()) {
    if (list.length) toast(sessionIsolation() ? isolatedFileHint : "The desktop chat accepts text only.", true);
    return;
  }
  const files = [...list], allowed = canAttachDesktopImages() ? files.filter(isDesktopImage) : files;
  if (allowed.length < files.length) toast("Choose a local PNG, JPEG, WebP, or GIF image.", true);
  const added = [...new Set(allowed)].filter((file) => !state.files.includes(file));
  for (const file of added) {
    if (!file.workspacePath && !(file instanceof LocalOriginal))
      composerUploads.set(file, {id: chatRequestId(), size: file.size, offset: 0, complete: false, error: "", request: null});
  }
  state.files.push(...added);
  renderChips();
  renderDesktopComposer();
  for (const file of added) uploadComposerFile(file);
}
function attachmentThumb(file) {
  const source = file instanceof LocalOriginal ? file.source : file;
  return source?.type?.startsWith("image/") ? URL.createObjectURL(source) : "";
}
function originalChip(file, thumb, i, task = false) {
  const icon = thumb ? `<img class="th" src="${thumb}" alt="">` : `<span class="th">${ic(isDesktopImage(file) ? "image" : "link")}</span>`;
  return `<span class="chip local-original${task ? " tp-file" : ""}" title="${esc(file.path)}">
    ${icon}<span class="chip-copy"><span class="nm">${esc(file.name)}</span>
      <small class="chip-source">Original · ${fmtSize(file.size)}</small></span>
    <button type="button" ${task ? "data-tp-remove" : "data-i"}="${i}" aria-label="Remove ${esc(file.name)}">${svg("x")}</button></span>`;
}
function renderChips() {
  for (const u of state.chipUrls || []) URL.revokeObjectURL(u);
  state.chipUrls = [];
  $("#chips").innerHTML = state.files.map((f, i) => {
    const thumb = attachmentThumb(f);
    if (thumb) state.chipUrls.push(thumb);
    if (f instanceof LocalOriginal) return originalChip(f, thumb, i);
    const upload = composerUploads.get(f);
    const th = thumb ? `<img class="th" src="${thumb}" alt="">` : `<span class="th">${ic("file")}</span>`;
    return `<span class="chip"${upload ? ` data-chat-upload="${upload.id}"` : ""}>${th}<span class="chip-copy"><span class="nm" title="${esc(f.workspacePath || f.name)}">${esc(f.name)}</span>
      <small class="chip-source">${f.workspacePath ? "Workspace" : upload ? uploadChipStatus(upload) : "This device"}</small></span>
      ${upload ? `<button type="button" class="${upload.error ? "" : "hidden"}" data-upload-resume="${i}" aria-label="Resume upload of ${esc(f.name)}">Resume</button>` : ""}
      <button type="button" data-i="${i}" aria-label="Remove ${esc(f.name)}">${svg("x")}</button></span>`;
  }).join("");
  for (const file of state.files) {
    const upload = composerUploads.get(file);
    if (upload) updateUploadChip(upload);
  }
}
$("#chips").onclick = (e) => {
  const resume = e.target.closest("button[data-upload-resume]");
  if (resume) return uploadComposerFile(state.files[+resume.dataset.uploadResume]);
  const b = e.target.closest("button[data-i]");
  if (!b) return;
  const [removed] = state.files.splice(+b.dataset.i, 1);
  composerUploads.get(removed)?.request?.abort();
  renderChips();
  renderDesktopComposer();
};

const attachmentDialog = $("#dlg-composer-attach");
let attachmentView = null;
function attachmentScope() {
  if (!canAttachFiles() || !state.route.startsWith("s/") || taskChatChanged() || messageDraftKey !== draftKey(state.cur)) return null;
  return {hash: location.hash, draft: messageDraftKey, epoch: state.taskPanelEpoch, tab: state.tab, recipient: state.sessionTaskMemberId};
}
function sameAttachmentScope(scope) {
  const current = attachmentScope();
  return Boolean(scope && current && scope.hash === current.hash && scope.draft === current.draft
    && scope.epoch === current.epoch && scope.tab === current.tab && scope.recipient === current.recipient);
}
function chooseDeviceAttachment(scope) {
  if (!sameAttachmentScope(scope)) return;
  const previous = $("#file"), picker = previous.cloneNode();
  previous.replaceWith(picker);
  picker.accept = sessionImagesOnly() ? desktopImageAccept : "";
  picker.onchange = (event) => {
    if (sameAttachmentScope(scope)) addFiles(event.target.files);
    event.target.value = "";
  };
  picker.click();
}
function sessionAttachmentChoice(paste = false) {
  const scope = attachmentScope();
  if (!scope) return null;
  const session = originalSession(state.cur, sessionIsolation());
  return {
    input, scope, session, render: renderDesktopComposer,
    current: () => sameAttachmentScope(scope) && originalSession(state.cur, sessionIsolation()) === session,
    copy: () => chooseDeviceAttachment(scope),
    add: files => addFiles(paste ? files.map((f, i) => f instanceof File && f.name === "image.png"
      ? new File([f], `pasted-${Date.now()}-${i}.png`, {type: f.type}) : f) : files)
  };
}
$("#composer-attach").onclick = e => {
  const choice = sessionAttachmentChoice();
  if (!choice) return;
  if (e.altKey) choice.copy();
  else if (canChooseWorkspaceFiles()) showAttachmentChoices(choice);
  else if (choice.session) selectAttachments(choice);
  else choice.copy();
};
function showAttachmentChoices(choice, error = "") {
  attachmentView?.request?.abort();
  attachmentView = {choice, scope:choice.scope, path: "", items: [], request: null};
  $("#attach-local .txt").textContent = choice.session ? "Use original on this Mac" : "Upload from this device";
  $("#attach-copy").classList.toggle("hidden", !choice.session);
  $("#attach-workspace").classList.toggle("hidden", choice.input !== input || !canChooseWorkspaceFiles());
  $("#attach-original-error").textContent = error;
  $("#attach-original-error").classList.toggle("hidden", !error);
  $("#attach-sources").classList.remove("hidden");
  $("#attach-workspace-browser").classList.add("hidden");
  $("#attach-list").textContent = "";
  $("#attach-status").textContent = "";
  attachmentDialog.showModal();
}
function useAttachmentChoice(copy) {
  const choice = attachmentView?.choice;
  attachmentDialog.close();
  if (!choice?.current()) return;
  if (choice.session && !copy) selectAttachments(choice);
  else choice.copy();
}
$("#attach-local").onclick = e => useAttachmentChoice(e.altKey);
$("#attach-copy").onclick = () => useAttachmentChoice(true);
$("#attach-workspace").onclick = () => {
  $("#attach-sources").classList.add("hidden");
  $("#attach-workspace-browser").classList.remove("hidden");
  listWorkspaceAttachments("");
};
attachmentDialog.onclose = () => {
  if (attachmentDialog.open) return;
  attachmentView?.request?.abort();
  attachmentView = null;
};
async function listWorkspaceAttachments(path) {
  const view = attachmentView;
  if (!view || !sameAttachmentScope(view.scope) || !canChooseWorkspaceFiles()) return;
  view.request?.abort();
  const request = view.request = new AbortController();
  const current = () => attachmentView === view && attachmentDialog.open && !request.signal.aborted && sameAttachmentScope(view.scope);
  view.path = path;
  view.items = [];
  $("#attach-path").textContent = path || "Workspace";
  $("[data-attach-up]", attachmentDialog).classList.toggle("hidden", !path);
  $("#attach-list").textContent = "";
  $("#attach-status").textContent = "Loading…";
  try {
    const folder = await api("/api/fs?path=" + encodeURIComponent(path), {signal: request.signal});
    if (!current()) return;
    view.items = folder.items;
    $("#attach-list").innerHTML = view.items.map((item) => `<button type="button" class="choice" data-attach-item="${esc(item.name)}">
      ${ic(item.dir ? "folder" : "file")}<span class="txt">${esc(item.name)}${!item.dir && Number.isFinite(item.size) ? `<small>${fmtSize(item.size)}</small>` : ""}</span></button>`).join("");
    $("#attach-status").textContent = view.items.length ? "" : "This folder is empty.";
  } catch (error) {
    if (current()) $("#attach-status").textContent = error.message;
  }
}
$("[data-attach-up]", attachmentDialog).onclick = () => {
  if (attachmentView) listWorkspaceAttachments(attachmentView.path.split("/").slice(0, -1).join("/"));
};
$("#attach-list").onclick = (event) => {
  const row = event.target.closest("[data-attach-item]"), view = attachmentView;
  if (!row || !view || !sameAttachmentScope(view.scope) || !canChooseWorkspaceFiles()) return;
  const item = view.items.find((entry) => entry.name === row.dataset.attachItem);
  if (!item) return;
  const workspacePath = [view.path, item.name].filter(Boolean).join("/");
  if (item.dir) { listWorkspaceAttachments(workspacePath); return; }
  if (!state.files.some((file) => file.workspacePath === workspacePath)) addFiles([{name: item.name, workspacePath}]);
  attachmentDialog.close();
};
function sessionTransfer(data, paste = false) {
  if (state.tab === "screen" || !data?.files?.length) return;
  const choice = sessionAttachmentChoice(paste);
  if (choice?.session) selectAttachments(choice, data);
  else if (choice) choice.add([...data.files]);
  else if (!canAttachFiles()) addFiles(data.files);
}
input.onpaste = e => {
  if (e.clipboardData?.files?.length) { e.preventDefault(); sessionTransfer(e.clipboardData, true); }
};
const comp = $("#composer");
$("#session").ondragover = (e) => { e.preventDefault(); if (state.tab !== "screen" && canAttachFiles()) comp.classList.add("drop"); };
$("#session").ondragleave = (e) => { if (!e.relatedTarget || !$("#session").contains(e.relatedTarget)) comp.classList.remove("drop"); };
$("#session").ondrop = (e) => { e.preventDefault(); comp.classList.remove("drop"); sessionTransfer(e.dataTransfer); };
comp.onsubmit = async (e) => {
  e.preventDefault();
  if (state.tab === "screen") return;
  const view = mappedDesktopView();
  if (view) return submitMappedDesktopDraft(view);
  if (usesDesktopComposer() || composerSending || composerTranslating || !state.cur || $("#send").disabled) return;
  const session = state.cur, native = readsNativeConversation(), key = draftKey(session);
  const shortcut = hasTerminal(session) && sideCommand(input.value);
  if (shortcut) {
    if (state.files.length || sessionTaskDraft()?.draft.refs.length)
      return toast("Remove attachments and references to ask a side question.", true);
    const revision = composerDraftRevision;
    if (await state.btw.shortcut(shortcut.question) && revision === composerDraftRevision && messageDraftKey === key) {
      writeMessageDraft(key, "");
      input.value = "";
      grow();
      renderDesktopComposer();
    }
    return;
  }
  if (taskChatChanged() || state.taskChatError) return;
  const binding = native ? nativeBinding(session) : "", holdKey = native ? nativeHoldKey(session) : "";
  if (native && (!binding || !state.nativeChatReady || nativeChatWaiting() || nativeSendHeld(holdKey))) return;
  if (sameS(desktopTuiOperation?.session, state.cur)) return toast("Wait for the desktop action to finish.", true);
  if (desktopTuiTerminal?.terminal?.inputPending) return toast("Wait for the terminal input to finish.", true);
  const text = input.value, sentDraftRevision = composerDraftRevision;
  const files = canAttachFiles() ? [...state.files] : [];
  if (files.some((file) => !attachmentReady(file))) return;
  const scope = sessionTaskDraft(), references = scope?.draft.refs.map((item) => item.ref) || [];
  const includeContext = scope?.draft.composerContext === true;
  const mode = chosenFollowup(sessionFollowup);
  const expectedChat = mode && !scope ? state.read?.followup_chat : "";
  if (!text.trim() && !files.length) return;
  const path = taskChatUrl(session, "/send");
  let outgoing = text, retryKey = null;
  if (chatCanTranslate() && hasHanText(text)) {
    const translateKey = chatTranslationKey(session), generation = translationGeneration;
    const panelEpoch = state.taskPanelEpoch, tabRevision = translationTabRevision, draftRevision = composerDraftRevision;
    if (native && !files.length) retryKey = desktopTranslationAttemptKey(session, path, generation, draftRevision, text, references, includeContext);
    const cached = retryKey && composerRetryTranslation?.key === retryKey ? composerRetryTranslation.text : undefined;
    composerTranslating = true;
    renderDesktopComposer();
    try {
      outgoing = await translateOutgoingText(text, generation, cached);
    } catch (error) {
      toast("Translation failed. " + error.message, true);
      return;
    } finally {
      composerTranslating = false;
      renderDesktopComposer();
    }
    const currentSession = state.sessions.find((candidate) => sameS(candidate, session));
    if (outgoing === null || generation !== translationGeneration || panelEpoch !== state.taskPanelEpoch
        || tabRevision !== translationTabRevision || draftRevision !== composerDraftRevision
        || !sameS(state.cur, session) || input.value !== text || messageDraftKey !== key || !chatCanTranslate()
        || !currentSession || chatTranslationKey(currentSession) !== translateKey || chatTranslationKey(state.cur) !== translateKey
        || taskChatUrl(state.cur, "/send") !== path || $("#send").disabled || files.length !== state.files.length
        || files.some((file, index) => file !== state.files[index])
        || (scope && (includeContext !== scope.draft.composerContext
          || JSON.stringify(references) !== JSON.stringify(scope.draft.refs.map((item) => item.ref))))) return;
  }
  if (mode !== chosenFollowup(sessionFollowup) || (mode && !scope && (!expectedChat || expectedChat !== state.read?.followup_chat))) return;
  const issue = mode && followupIssue(outgoing, references.length, state.cur, files, sessionIsolation());
  if (issue) return toast(issue, true);
  if (sessionIsolation() && ((!mode && files.length) || references.length || includeContext))
    return toast("Remove attachments and references before sending to an isolated agent.", true);
  const requestId = scope ? chatRequestId() : "";
  const payload = {text: outgoing};
  if (mode) payload.followup = mode;
  if (expectedChat) payload.expected_chat = expectedChat;
  if (originalMismatch(files, originalSession(state.cur, sessionIsolation()))) return toast(originalRecipientHint, true);
  const uploadIds = files.filter(file => !file.workspacePath).map(file =>
    file instanceof LocalOriginal ? file.id : composerUploads.get(file).id);
  const workspaceFiles = files.filter((file) => file.workspacePath).map((file) => file.workspacePath);
  if (uploadIds.length) payload.upload_ids = uploadIds;
  if (workspaceFiles.length) payload.workspace_files = workspaceFiles;
  if (native) payload.conversation_id = binding;
  if (scope) {
    payload.request_id = requestId;
    if (!mode) payload.include_task_context = includeContext;
  }
  if (references.length) payload.references = references;
  composerSending = session;
  composerRetryTranslation = null;
  if (scope) {
    Object.assign(scope.draft, {held: true, requestId, notice: "", error: false});
    saveTaskGroupDraft(scope.task.id, scope.member.id, scope.draft);
  } else if (native) recordNativeSendHold(holdKey, true);
  if (desktopTuiView) {
    abortDesktopTuiRead();
    invalidateDesktopDraft(desktopTuiView);
  }
  renderDesktopTui();
  try {
    const r = await post(path, payload);
    if (native || scope || mode) {
      if (r?.ok !== true || (mode && r.followup !== mode)) throw new Error("Could not confirm the message was sent.");
    }
    if (mode) toast(followupReceipt(mode, r, session.agent));
    if (native) desktopSendRecovery.delete(holdKey);
    if (scope) {
      const used = new Set(references.map(taskGroupRefKey));
      scope.draft.refs = scope.draft.refs.filter((item) => !used.has(taskGroupRefKey(item.ref)));
      Object.assign(scope.draft, {held: false, requestId: "", composerContext: false});
    } else if (native) recordNativeSendHold(holdKey, false);
    if (messageDraftKey === key && input.value === text && sentDraftRevision === composerDraftRevision) {
      writeMessageDraft(key, ""); input.value = ""; grow();
    } else if (messageDraftKey !== key && readMessageDraft(key) === text) writeMessageDraft(key, "");
    if (messageDraftKey === key && files.length) {
      const sent = new Set(files);
      state.files = state.files.filter((file) => !sent.has(file));
      renderChips();
    }
    if (r.warnings?.length) toast(r.warnings.join("\n"), true);
    setTimeout(poll, 600);
  } catch (err) {
    if (retryKey && err.delivery === "not_attempted") composerRetryTranslation = {key: retryKey, text: outgoing};
    if (native && err.delivery === "not_attempted"
        && (/selected window is minimized|image picker|file picker|add menu|upload menu|prepare the desktop images/i.test(err.message))) {
      desktopSendRecovery.set(holdKey, files.length ? "image" : "window");
    }
    if (scope) {
      scope.draft.held = err.delivery !== "not_attempted";
      if (!scope.draft.held) scope.draft.requestId = "";
      Object.assign(scope.draft, {notice: err.message, error: true});
    } else if (native && err.delivery === "not_attempted") recordNativeSendHold(holdKey, false);
    toast(err.message, true);
  }
  finally {
    composerSending = null;
    if (scope) {
      saveTaskGroupDraft(scope.task.id, scope.member.id, scope.draft);
      loadTaskGroup(scope.task.id);
    }
    renderDesktopTui();
  }
};

/* ---------- boot ---------- */
async function start() {
  $("#app").classList.remove("hidden");
  hydrateIcons();
  // What this hub offers (hub.toml): a plain install has no Network page or join-site links.
  state.hub = await api("/api/hub").catch(() => ({ network: true, desktop_apps: false }));
  state.tracking = !!state.hub.tracked_artifacts;
  $$('#nav a[data-r="network"]').forEach((a) => a.classList.toggle("hidden", !state.hub.network));
  $$('#nav a[data-r="usage"]').forEach((a) => a.classList.toggle("hidden", !state.hub.token_usage));
  await Promise.all([loadTranslationSettings(), refresh().catch((e) => toast(e.message, true))]);
  route();
  watchChanges();
  setInterval(() => refresh().catch(() => {}), 30000);  // fallback; changes normally arrive through watchChanges
  setInterval(() => {
    if (!document.hidden) {
      if (taskGroupCurrent(state.taskId) && followupCli(taskGroupParticipant(taskGroupRecord(state.taskId)))) loadTaskGroup(state.taskId);
      if (state.sessionTaskId && followupCli(state.cur)) loadTaskGroup(state.sessionTaskId);
    }
    const view = mappedDesktopView();
    if (view && !document.hidden && !view.sending && !view.draftTimer && desktopComposition?.view !== view) {
      reviewDesktopDraft();
    }
  }, 2500);
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state.route.startsWith("s/") && state.cur) poll();
});
window.addEventListener("pagehide", () => {
  stopDesktopTerminal();
  abortDesktopTuiRead();
  if (desktopTuiView) {
    cancelDesktopSubmission(desktopTuiView);
    invalidateDesktopDraft(desktopTuiView);
    desktopTuiView.chatgptFresh = false;
  }
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted && desktopTuiView) {
    syncSessionTabs(state.cur);
    if (mappedDesktopView()) reviewDesktopDraft();
  }
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$$("dialog[open]").length && !/INPUT|TEXTAREA/.test(document.activeElement?.tagName) && !$("#panel").classList.contains("hidden")) closePanel(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
hydrateIcons();
async function boot() {
  const ticket = /^#local-login=([a-f0-9]{64})$/.exec(location.hash);
  if (ticket) {
    history.replaceState(null, "", "#agents");
    try {
      await post("/api/login", {ticket: ticket[1]});
      $("#login").classList.add("hidden");
      return start();
    } catch {
      // An expired one-time ticket can still have a valid cookie.
      $("#login").classList.add("hidden");
    }
  }
  return api("/api/nodes").then(start).catch(() => showLogin());
}
boot();
