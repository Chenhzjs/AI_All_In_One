# AIHub — guide for AI agents working on this repo

AIHub connects the user's **native** AI agents (Claude Code, Codex, ChatGPT/Claude desktop apps, …) across their
machines (Mac, Windows, Linux) and devices (phone, laptop) through one hub. It is **not** an AI client: no model API,
no own chat engine. Agents keep their own UI, subscription, tools and context; AIHub types into them, reads what they
answered, moves work between them, and keeps a shared workspace (projects, tasks, handoffs, memory, artifacts).

Read this file first; `README.md` is the user-facing setup guide.

## Principles (keep them)

- **Reuse what exists**: tmux for terminal agents, the agents' own session logs for output, GUI2TUI (Accessibility)
  for desktop apps, SFTP/Mountain Duck for file sync, MCP for agent-to-agent, Markdown files for data. No database,
  no build step, one Python dependency (`aiohttp`).
- **Nodes never run arbitrary commands.** (Exception by design: node auto-update replaces the node's own code with the
  hub's package, verified against the announced version hash; `auto_update = false` in node.toml turns it off.) A node only starts the agent commands listed in its `[presets]`, types into
  tmux panes / listed GUI apps, and reads logs under the agents' own homes. Keep it that way.
- **Files are the source of truth.** Tasks, projects, handoffs and memory are plain Markdown in the workspace so people
  (via Mountain Duck) and agents (via their file tools) can edit them directly. Parsers must tolerate hand/agent edits.
- **Completion is decided by evidence**, not by an agent's claim (see "Tasks").
- Minimal, honest UI: report blocked/unknown rather than guess.
- **Live UI**: nothing on screen may need a manual reload. Every successful change request bumps the hub revision
  (`Hub.errors_mw` → `Hub.changed`), and background events call `Hub.changed()` themselves (nodes connecting, mounts
  finishing, tasks saved via `Store.on_change`). The web app long-polls `/api/changes` (`watchChanges` in app.js) and
  redraws the current page; a page that loads its own data registers its redraw in `LIVE_PAGES`. New background state
  → call `self.changed()`; new self-loading page → add it to `LIVE_PAGES`. Redraws skip while the user types or a
  dialog/menu is open.
- **Transfers show progress**: any download/upload shows a bar with done/total (installer: curl bars; web: node reports
  progress through an RPC the page polls, e.g. `rpc_spaces_progress`).

## Architecture

```
browser (PWA)  ──HTTP──▶  hub  ◀──MCP (/mcp)── agents calling agents
                          │  aiohttp app; owns the workspace folder
                          ▼  one WebSocket per node (node connects OUT to the hub; JSON RPC)
                node (one per machine)
                 ├─ tmux.py   terminal agents: paste input, capture screen, read session logs
                 └─ gui.py    desktop apps via GUI2TUI's `gui2tui-agent` JSONL bridge
```

- **Hub** (`aihub hub`): web app, REST API, node relay, MCP server, tasks/projects/handoffs, agent calls, task runs.
  Runs on the always-on server. State in memory: connected nodes, active/recent agent calls, task-run phases
  (lost on restart). Everything durable is in the workspace.
- **Node** (`aihub node`): daemon on each machine with agents. Keeps one outbound WebSocket to the hub, answers RPCs.
- **Workspace**: a folder on the hub (`/data/aihub/workspace` in production), mounted on devices with Mountain Duck
  (SFTP). Nodes report their mount path (`workspace` in node.toml) so the hub can translate paths between machines
  (`Hub.to_rel` / `Hub.from_rel`).

## Repo map

| File | What it does |
|---|---|
| `aihub/__main__.py` | CLI: `aihub hub`, `aihub node`, `aihub init {hub,node}` |
| `aihub/config.py` | TOML config load/init; templates document every option |
| `aihub/hub.py` | `Hub`: auth middleware, REST handlers, node relay (`NodeConn.call`), handoff, MCP (`mcp_one`, `mcp_tool`, `MCP_TOOLS`), workspace `AGENTS.md` template (`WORKSPACE_AGENTS_MD`) |
| `aihub/node.py` | `Node`: WebSocket loop, `rpc_*` methods (list_sessions, read, send, keys, launch, kill, history, history_read, resume), file download for attachments |
| `aihub/tmux.py` | list panes + detect agent by process tree, `read` (paged messages + screen + state), `send` (bracketed paste then Enter), `keys` (allow-listed), `launch` (detached tmux session, sets `@aihub_agent`, `@aihub_transcript`, env `AIHUB_CALLER`), screen-state heuristics (`BUSY_RE`, `ATTENTION_RE`) |
| `aihub/transcripts.py` | Incremental parsers for Claude Code (`~/.claude/projects/*/*.jsonl`) and Codex (`~/.codex/sessions/**/rollout-*.jsonl`) logs; `page()` windowing; `history()` past-session scan |
| `aihub/gui.py` | GUI agents through `gui2tui-agent` (observe → `replace_text` into input → Send action → diff new text as reply); best-effort attach via the OS file chooser |
| `aihub/tasks.py` | Task file parse/render, `Store` (tasks live in `projects/<slug>/tasks/` or `tasks/`), projects |
| `aihub/calls.py` | `ask_agent` (blocking agent-to-agent call), loop protection, MCP permission `Policy` |
| `aihub/runner.py` | Run a task on an agent and verify its acceptance criteria independently |
| `aihub/task_chats.py` | Task members: start/replace/configure/remove agents on a task, messages to them, context sharing (`task_brief`, `read_member`) |
| `aihub/agent_settings.py` | Model/effort choices (CLI `--help`, recent logs, `[options.<preset>]`) and what a session uses now (its log) |
| `aihub/chat_context.py` | Search linked chats' recent replies; quote selected excerpts into a message (MCP `search_task_replies`) |
| `aihub/provision.py`, `web/connect.js` | Connect a machine: subnet scan, one-time install link bound to the chosen IP (or SSH), per-node tokens (`hub.nodes.json` next to hub.toml) |
| `aihub/shares.py`, `shares_node.py`, `web/spaces.js` | Shared spaces: folders on one machine mounted on others (rclone serve webdav / mount), per-machine choice |
| `aihub/network.py`, `web/network.js` | Network page `#network`: the private network's devices (graphWAN agents, WireGuard, EasyTier phones), whether phones reach each one directly (EasyTier) or through the relay, and adding a phone (EasyTier config) or a computer (graphWAN agent invitation + install command). Proxies the join site's backend (`network_api` in hub.toml, loopback, `X-Join: 1`); the hub holds no graphWAN credentials |
| `aihub/onboarding.py`, `setup_probe.py` | Setup page: machines/nodes/shared spaces registry (`projects/aihub-setup/.onboarding.json`) and the shared-folder read/write check |
| `aihub/history_store.py`, `transcript_export.py` | Copies of project chats from the nodes' native logs in `<hub.toml>.history/` (node exports pages, hub appends) |
| `aihub/chat_uploads.py` | Resumable chat uploads (staging in `.chat-uploads/`, finished files in `inbox/`) |
| `aihub/translation.py` | Optional display-only translation through a configured model API (Settings) |
| `aihub/desktop_pty.py`, `desktop_terminal.py` | Desktop apps only: live GUI2TUI terminal in the browser (Windows ConPTY) |
| `aihub/web/task.js` | Task page `#t/<id>`: members in the header, merged timeline, `@name` / `@all` composer with attachments (resumable uploads, paste/drop) |
| `aihub/web/overview.js` | Task overview panel (one click on a card): goal, agent-written Status, progress, agents, activity |
| `aihub/web/` | The PWA: `index.html` (static markup + dialogs), `app.js` (all logic, hash router, vanilla JS), `style.css` (tokens, light/dark) |
| `deploy/` | systemd (hub, Linux node), launchd (macOS node), Windows scheduled-task installer |
| `tests/test_core.py` | Unit tests for pure logic (task files, paging, parsing, policy) |
| `tests/screenshot.py` | Headless-Chromium screenshots of the web app (visual check) |
| `tests/fake_chat_gui.py` | GTK "chat app" to exercise the GUI2TUI path headlessly |

## Key flows

**Connecting a machine** — Setup → "Connect a machine": `GET /api/setup/scan` pings the hub's /24; `POST /api/setup/pair`
makes a 10-minute code bound to the chosen IP; the machine runs `curl …/install/<code> | sh` (Windows: inside WSL), which
installs the node from `/install/<code>/aihub.tar.gz`, with uv, Python 3.12 and wheels that the hub caches in
`~/.cache/aihub/bootstrap` (refreshed weekly, stale copy kept if a refresh fails) and serves too, so a machine needs
no access to GitHub or PyPI; writes node.toml with a token issued for that node only
(`auto_presets = true`), and sets up autostart (systemd --user / launchd). `POST …/pair/<code>/ssh` runs the same over SSH.
`GET /api/setup/pair/<code>` reports the checks. The workspace is found by the marker `.aihub-workspace` (hub id) in its root: the installer and Setup's
"Find it" (`/api/setup/nodes/<n>/find-workspace`) search the given path, its subfolders and usual mount places (WSL: also the
Windows side, printing a drvfs mount command); "Use this path" (`…/workspace`) saves it in node.toml. Nodes take PATH from the
user's interactive shell and link agent CLIs found under other names/aliases into `~/.aihub/bin/agents`. Machines not on the subnet yet: step 1 links to `join_url` from hub.toml (e.g. a
graphWAN/WireGuard onboarding site) and asks to scan again after joining. Node tokens only open `/ws/node` (as their own name), `/mcp`, `/fs/inbox/`, `/node/package` and `/node/rclone/`.
Setup tasks contain only `hub:` checks (`node X online`, `node X workspace mounted`, `node X agent Y`), which
`Hub.refresh_setup_tasks` ticks itself; no agent works on them.

**Updating a node** — nodes report `version` (hash of their aihub code, `provision.code_version`); Setup flags nodes whose
version differs from the hub's code (`outdated`). "Update" (`POST /api/setup/nodes/<n>/update`) makes the same one-time install
command for the node's IP, name, platform and workspace; the installer keeps an existing node.toml (only hub, token and a found
workspace change) and reuses uv, Python, the venv and installed dependencies, so an update downloads only the node package
(~130 KB; `provision.package()` leaves out `web/`), and the check passes when the node reconnects with the hub's version. Automatic: when a node connects with an older
version (e.g. after the hub was updated and restarted), `Hub._auto_update` calls node `rpc_update(version)` once per hub
version: the node downloads `/node/package` (node tokens may), `provision.install_package` unpacks it beside
site-packages/aihub, checks `code_version` == version, swaps it in, and the node re-execs itself (same PID; tmux keeps
running). Source checkouts (editable installs such as the hub's own node) are never overwritten, only restarted when their
files already match. Failures show on the node's card (`update_error`); the manual Update remains for old nodes. New
dependencies still need the manual Update (auto-update replaces only the aihub package).
Setup cards: one status line per concern (version, workspace, agents) with its action; everything else is in the ⋯ menus,
each entry with a one-line explanation.

**Shared spaces** — a space is a folder on one machine (its owner node), mounted on the machines you pick (Setup →
Shared spaces; `shares.py` on the hub, `shares_node.py` on nodes, `web/spaces.js`). The hub keeps the list in
`hub.spaces.json` next to hub.toml (0600; per-space WebDAV password and port from 18700) and pushes the desired state with
node `rpc_spaces_apply(serve, mounts)` on every connect and change. The owner runs `rclone serve webdav` on its VPN address
(WSL: the Windows `rclone.exe` via interop, because WSL's NAT accepts no inbound connections; Windows Firewall may need the
rule Setup shows); others run `rclone mount` (Linux/WSL, needs fuse3) or `rclone nfsmount` (macOS) at `~/aihub-spaces/<space>`
with a disk read cache, 1 s write-back and 5 s listing cache. Machines connect directly (the hub only coordinates);
`Shares.watch` restarts dead shares/mounts every 30 s. rclone binaries come from the hub (`/node/rclone/<target>`, cached
from downloads.rclone.org). The hub's own node shares the workspace as space `workspace`; mounting it sets the node's
`workspace`. Folder picker: node `rpc_list_dirs`. Speed: fine for documents and big files; many small files one after
another are slow over a high-latency link (each file access is a round trip).
Per machine the mode is **mount** (live) or **sync** (`Shares.start_sync`: a local copy at the same path, `rclone bisync`
every 10 s with `--resilient --recover`, conflicts keep both files (`name.conflict1`, newer wins), rclone's max-delete guard
on; progress parsed from `--use-json-log --stats`). The node reports sync state through `rpc_spaces_progress` (the hub
merges it into `/api/shares`). Stopping a sync keeps the copy; mounting over a non-empty copy renames it to
`<space>.local-copy`. The hub remembers each owner's last address, so syncs keep running (and catch up) while it is offline. The old SFTP "spaces/connections" in the
setup registry are no longer shown.

**Configuring agents** — Setup → node card → "Configure agents": `GET /api/setup/nodes/<n>/agents` (node `rpc_agent_status`:
version, signed in, MCP url per agent), `POST …/agents/<agent>/mcp` (node `rpc_connect_mcp` writes an `aihub` MCP server with the
node's own token: `claude mcp add --scope user`, `~/.codex/config.toml`, `~/.gemini/settings.json`), `POST …/presets/<p>/defaults`
(model/effort stored in the setup registry; `TaskChats.start` uses them when a task doesn't choose). Node tokens work on `/mcp`.
"Remove" hides an agent on that machine (`POST …/agents/<agent>/hidden`, node `rpc_hide_agent`, saved as `hide_agents` in
node.toml so detection doesn't bring it back): its presets go, so nothing new starts with it (Add agent, runs, resume),
and starting/resuming it fails with "removed from AIHub … Show again". Running sessions, task members' existing chats and
History are untouched. Its setup-checklist line is dropped.

**Task members** — a task's agents (`task_chats` in the task file; the assignee is an implicit member). `POST
/api/tasks/{tid}/members` starts a preset (with `model`/`effort`, mapped to CLI flags by `node.AGENT_OPTION_FLAGS`) in the
task's folder and sends the task brief; `replace` gives a member a new session and keeps the old one in `previous`.
`PATCH …/chats/{id}` renames, or restarts the session with `--resume` and new model/effort; `DELETE` removes the member.
Claude Code/Codex members are pinned to their conversation log; Gemini and other agents to their tmux pane (screen only).
The brief ends with a scope rule (`TaskChats.work_scope`: stay in the project folder, ask before reaching outside or installing
toolchains). Every message to a member ends with a two-line context note (other members, MCP tools); `context_sharing: off` in the task
makes `task_brief` / `read_member` / `search_task_replies` refuse.

**Task overview** — one click on a task card opens the overview panel (`web/overview.js`): goal (description), Status,
progress, agents, recent activity; a double click (or "Open task") goes to `#t/<id>`. The Status is the task file's
`## Status` section (`summary`, with `summary_by` / `summary_at` in the header). The task's agents keep it current: every
message to a member ends with `task_chats.summary_note` asking for MCP `update_task(summary=…)`, and the workspace AGENTS.md
says the same. "Ask for an update" (`POST /api/tasks/<id>/summary`) sends one idle member a short request. The overview
marks a Status older than the latest activity. No model API on the hub: the agents that do the work write it.

**Reading a session** — `GET /api/nodes/{node}/sessions/{session}?since=&before=&limit=&screen=0|1&screen_hash=`
→ node `rpc_read` → `tmux.read` / `GuiAgent.read`. Messages are an append-only list with **absolute indices**:
response has `messages, first, total, has_more`. Client polls with `since=total` (gets only new messages); if the
returned `first != since` it must replace its list. `before=first` pages older messages. The screen is returned only
when requested and changed (`screen_hash`). `state` is `idle | busy | attention` (from the bottom of the screen).
Session ids: `tmux:%<pane>` or `gui:<name>`.

**Sending** — multipart `POST …/send` (text + files). Hub stores uploads in `workspace/inbox/`, the node downloads them
to `~/.aihub/inbox/` and appends local paths to the text (Claude Code turns image paths into attachments). tmux input
is one bracketed paste + Enter (Claude Code shows it as `<pasted_content>`; the parser unwraps it).

**Handoff** — `Hub.handoff`: reads the source conversation, writes `handoffs/<stamp>-<node>-<agent>.md` (header lines
`- From:` / `- To:` / `- Task:` are parsed by `handoff_list`), then sends a pointer prompt to an existing session or
starts a preset in the translated project folder.

**Agent calls** — MCP `ask_agent` → `Calls.ask`: writes `[AIHub call <id> from …, depth d/max]` into the target's
message, waits (`Calls.wait`) until a reply after that marker exists and the agent is idle (background shells count as
busy), or returns `needs_input` / `timeout`. Refused when exceeding `max_depth`, re-entering the chain, targeting an
agent already handling a call or busy, or above `max_concurrent`. Caller identity: `call_id` argument or the
`X-AIHub-Caller: node/tmux-session-name` header (`AIHUB_CALLER` env is set for agents AIHub starts).

**Tasks** — see the format below. `Runner.start` (UI "Run on agent", REST `/assign`, MCP `assign_task`) sends the task
plus machine facts and requires a final `AIHUB-RESULT: done|blocked|failed` block. On a claimed `done` (or no block),
`Runner.verify` evaluates `hub:` criteria itself and starts a **fresh** agent on the same machine to answer
`PASS|FAIL|UNKNOWN :: n :: evidence` per criterion; all PASS → `done`, any FAIL → `in_progress`, else `review`.
The verifier session is killed afterwards. MCP `update_task(status=done)` is converted into a verification.

**History / resume** — node `rpc_history` scans agent logs (cached by mtime/size), marks sessions with a live pane as
`running`; `rpc_resume` runs the machine's matching preset plus `--resume <id>` (Claude, which keeps appending to the
same log) or `resume <id>` (Codex) in the session's original cwd.
History shows (and the hub saves to `<hub.toml>.history/`, outside the workspace so agents can't read other projects' chats; older
copies in `workspace/history/` are moved there) only chats of AIHub projects: `Hub._history_place` = linked to a
task (member binding, a member's earlier session, or `assignee_conversation`; `Hub._task_links`) → that task's project, or
run inside `projects/<slug>/` of the node's workspace mount → that project; anything else is left out. Saved copies carry
`project`/`task` in their meta; copies that belong to no project are deleted by `HistoryStore.prune` on each sync.
The page groups by project and follows the project picker (`/api/history?project=`); project cards have "Chats".

## Protocols

- **Hub ↔ node**: node sends `{"type":"hello", name, os, hostname, workspace, presets, tmux, gui}` then answers
  `{"id","method","params"}` with `{"id","result"}` or `{"id","error"}`. Add a capability = add `rpc_<name>` on `Node`
  and a hub call site.
- **REST** (all JSON; auth by cookie `aihub` or `Authorization: Bearer <token>`): nodes, sessions, session
  read/send/keys/kill, launch, handoff(s), history (+read, resume), calls, stats, tasks (CRUD, assign, verify), projects,
  workspace files (`/api/fs`, `/fs/<path>` GET/PUT, upload). The route table is at the end of `hub.py`.
- **MCP** `/mcp`: streamable HTTP, JSON responses only (no SSE), methods `initialize`, `tools/list`, `tools/call`, `ping`.
  Tools: list_nodes, list_sessions, read_session, ask_agent, send_to_session, start_agent, handoff, list_projects,
  list_tasks, get_task, create_task, update_task, verify_task, assign_task. `tools/list` is filtered by the caller's
  policy; extra tokens in `[[mcp.tokens]]` work only on `/mcp`.

## Data formats

Workspace layout:
```
AGENTS.md            rules every agent reads (generated from WORKSPACE_AGENTS_MD if missing)
projects/<slug>/     AGENTS.md (+ CLAUDE.md = "@AGENTS.md"), tasks/T-0001.md, project files
tasks/               tasks without a project ("General")
handoffs/  inbox/  memory/  artifacts/
```

Task file (`tasks.py`; the folder decides the project, ids are unique across all folders):
```markdown
---
id: T-0004
title: Run the AIHub node on Windows
status: in_progress          # todo | in_progress | review | done
priority: high               # low | medium | high
tags: [Node, Windows]
assignee: claude
assignee_node: vps
assignee_session: tmux:%9
result: blocked              # what the worker claimed: done | blocked | failed
result_note: needs a Windows machine
verified: 2026-12-05 15:02 · 0/2 passed · by claude at vps
---
Description (Markdown).

## Acceptance                (checked only by verification: [x] pass, [!] fail, [ ] not verified)
- [ ] The scheduled task "AIHub node" exists on this Windows machine
- [x] hub: file artifacts/report.md exists     (hub checks: "hub: file <path> exists", "hub: node <name> online")

## Checklist                 (steps; anyone may tick)
- [ ] …

## Activity                  (- YYYY-MM-DD HH:MM · <kind> · <text>; kinds: event, comment, agent, verify, handoff)
```

Config: `~/.config/aihub/hub.toml` (`listen`, `token`, `workspace`, `desktop_apps` (default false), `network` (this hub is the private network's service node; `aihub init hub` asks,
default no; older configs: on when `join_url`/`network_api` is set. Off: no Network page, join links ignored; `/api/hub` tells the web app), `join_url`, `network_api`, optional `[mcp]` policy and `[tasks]`
`run_timeout`/`verify_timeout`) and `node.toml` (`name`, `hub`, `token`, `workspace`, `[presets]`, `[gui2tui]`,
`[[gui]]` apps with optional `input`/`send`/`attach` label regexes). See the templates in `config.py`.

## Working on it

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m unittest discover -s tests -v      # pure-logic tests, ~0.1 s

# throwaway hub + node on this machine (never point tests at the real workspace)
.venv/bin/aihub -c /tmp/t/hub.toml init hub --listen 127.0.0.1:8766 --token t --workspace /tmp/t/ws
.venv/bin/aihub -c /tmp/t/node.toml init node --name test --hub http://127.0.0.1:8766 --token t
.venv/bin/aihub -c /tmp/t/hub.toml hub & .venv/bin/aihub -c /tmp/t/node.toml node &

# UI check: screenshots at phone/desktop sizes, light/dark (prints JS exceptions)
.venv/bin/python -I tests/screenshot.py http://127.0.0.1:8766 t /tmp/shots "dash:1440x900:#" "phone:390x844:#tasks"
node --check aihub/web/app.js
```

- Web app changes need no restart (static files are read per request); Python changes need a restart.
- Prefer the throwaway hub above for experiments; real agents (Claude Code) cost the user's subscription — keep
  prompts tiny and stop sessions you start.
- GUI path: build GUI2TUI (tag `agent-isolation-2026-12-05`), `gui2tui setup persistent`, register
  `tests/fake_chat_gui.py` with `gui2tui --session managed app add …`, configure `[[gui]]` with `session = "managed"`.
  Don't add app-specific logic to GUI2TUI; app differences belong in `[[gui]]` regexes.

## Deployment notes

Machine-specific notes (where this copy runs, its addresses, services and public access) are kept out of git in
`local/DEPLOYMENT.md`; read it when it exists. General facts:

- The systemd units in `deploy/` run hub and node from an editable install, so `git pull` + restarting the services
  deploys. The node unit uses `KillMode=process` so restarting it does not kill tmux or the agents in it.
- After restarting the hub, nodes reconnect within a few seconds; calls made in that window see the node as offline.
- Shell gotcha: `pkill -f <pattern>` kills your own tool shell when the pattern appears in its command line. Anchor the
  pattern (`'^/opt/aihub/.venv/bin/python.*hub'`) or use the bracket trick (`'[f]ake_chat'`).

## Known gaps (good next steps)

- Desktop apps (`gui.py`, `desktop_*`, the desktop views in `app.js`) are switched off unless `desktop_apps = true` in
  hub.toml (`Hub.check_session` refuses `gui:` sessions). Plan: move them into an optional plugin.
- Hub errors: handlers raise ValueError (400), the conflict types in `hub.CONFLICTS` (409) or FileNotFoundError (404);
  `Hub.errors_mw` turns them into JSON. Don't add try/except per handler.

- Codex log parsing and `codex resume` are written to the documented format but untested; Gemini CLI etc. show only the
  screen. Desktop apps: text works on a test app, attachments are best-effort, no real app tested on Mac/Windows.
- No streaming (2 s polling; messages appear when written); tool results, diffs and images are not shown.
- Agent calls and task-run phases live in hub memory; a hub restart forgets them (press Verify afterwards).
- Screen-state detection (busy / needs input) is regex on the terminal; Claude Code UI changes can break it.
- No push notifications, single shared token, plain HTTP; the AI verifier is asked (not forced) to stay read-only.
- No integration tests; verify end-to-end changes against the throwaway hub and with screenshots.

## Conventions

- Python ≥ 3.11, stdlib + aiohttp only; small functions, comments explain *why*. Vanilla JS, no framework, no build.
- UI: use the CSS tokens in `style.css` (`--accent`, `--panel`, …), support light + dark and 390 px phones; icons are
  inline SVG paths in `P` in `app.js`.
- Commit messages: imperative summary; the repo is local-only (no remote configured).
