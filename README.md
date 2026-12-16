# AIHub

A small, self-hosted layer that turns the AI products you already use — Claude
Code, Codex, the ChatGPT app, Antigravity, … — into one personal working
environment across your machines.

AIHub is **not** another chat client and has no model API. Each agent keeps
its own interface, subscription, harness, tools and context handling. AIHub
only:

- gives you a dashboard of projects, a **task board**, agents, memory, handoffs and artifacts in one web app (PWA, works on a phone);
- shows every agent session on every machine;
- lets you type to any of them, with text, images and files, and read what the model answered;
- starts agents on any machine in a chosen project folder;
- **hands work off** from one agent to another (any machine, any product);
- keeps a shared workspace (projects, handoff notes, uploads, artifacts, memory) that every machine mounts;
- exposes all of this to the agents themselves through MCP, so Claude Code can ask Codex on another machine.

```
             phone / laptop browser (PWA)          agents as MCP clients
                          │  HTTPS/HTTP over the private network │
                          ▼                                      ▼
   ┌──────────────────────── hub (always-on server) ────────────────────────┐
   │  aihub hub: web app · REST · /mcp · node relay                         │
   │  workspace/  projects/ handoffs/ inbox/ artifacts/ memory/ AGENTS.md   │◄── SFTP (Mountain Duck,
   └───────────────▲──────────────────────▲──────────────────────▲──────────┘      rclone, sshfs)
          outbound WebSocket       outbound WebSocket      outbound WebSocket
   ┌───────────────┴──────┐ ┌─────────────┴────────┐ ┌───────────┴──────────┐
   │ Mac: aihub node      │ │ Windows: aihub node  │ │ Linux: aihub node    │
   │  tmux → claude/codex │ │  GUI2TUI (UIA) → apps│ │  tmux → claude/codex │
   │  GUI2TUI (AX) → apps │ │  WSL tmux → CLIs     │ │  GUI2TUI (AT-SPI)    │
   └──────────────────────┘ └──────────────────────┘ └──────────────────────┘
```

## How each piece is done (existing tools first)

| Need | How | Why |
|---|---|---|
| Shared files across devices | The hub's `workspace/` over **SFTP** (the existing sshd), mounted with **Mountain Duck** on Mac/Windows and `rclone mount`/`sshfs` on Linux | No sync server to run; Mountain Duck's smart sync caches files offline |
| Reach agents on other machines | Each machine runs `aihub node`, which keeps **one outbound WebSocket** to the hub | No inbound SSH, port forwarding or VPN config on Mac/Windows |
| TUI agents (Claude Code, Codex, Gemini CLI, …) | **tmux**: bracketed paste for input, `send-keys` for prompts like "trust this folder?", `capture-pane` for the screen | Agents run unchanged in their own TUI; you can still `tmux attach` locally |
| Model output from TUI agents | The agents' **own session logs** (`~/.claude/projects/*/*.jsonl`, `~/.codex/sessions/**/rollout-*.jsonl`), parsed incrementally | Clean user/assistant/tool messages instead of scraping the terminal; the screen view stays as a fallback |
| GUI agents (ChatGPT, Claude desktop, Antigravity, …) | [GUI2TUI](https://github.com/Chenhzjs/GUI2TUI) `gui2tui-agent` JSONL bridge (tag `agent-isolation-2026-12-05`): `replace_text` on the input, the public **Send** action, then read the app's public text back | Accessibility semantics only — no pixels, no remote desktop |
| Images and files | Uploaded once to the hub (kept in `workspace/inbox/`), fetched by the node into a local inbox, then passed as a path (TUI agents attach image paths natively) or through the app's own Attach → file chooser (GUI) | No dependency on sync latency |
| Handoff between agents | The hub writes the source conversation to `workspace/handoffs/<time>-….md`, translates paths for the target machine, then messages an existing agent or starts a new one pointing at the note | Plain Markdown in a shared folder; every agent can read it |
| Agent-to-agent | `/mcp` (MCP streamable HTTP): `ask_agent` (ask any agent on any machine and wait for its answer), `list_nodes`, `list_sessions`, `read_session`, `send_to_session`, `start_agent`, `handoff`, `list_projects`, `list_tasks`, `get_task`, `create_task`, `update_task`, `assign_task`. Guarded by per-token permissions and loop protection (see below) | Standard protocol that Claude Code, Codex, Antigravity, etc. already support |
| Tasks | One Markdown file per task, stored with its project in `workspace/projects/<project>/tasks/` (tasks without a project go to `workspace/tasks/`, shown as "General"). Each file has a small front-matter header, description, `## Checklist` and `## Activity`. The folder decides the project; moving a task in the UI moves its file. The board, the agents (through the mounted folder or MCP) and you (in any editor) all edit the same file. **Assign to agent** sends the agent the task file's path and asks it to tick the checklist, log progress and set `status: review` | Tasks sync with everything else over Mountain Duck; no database |
| Projects | Folders in `workspace/projects/` with an `AGENTS.md` (+ `CLAUDE.md` → `@AGENTS.md`) | Every agent picks up project context natively |
| Shared memory/conventions | `workspace/AGENTS.md` + `memory/` | The `AGENTS.md` convention is read by Codex, Antigravity, Gemini CLI and others; Claude Code reads it via `@AGENTS.md` |

## Install

Python ≥ 3.11 on every machine. One dependency (`aiohttp`).

```bash
git clone <this repo> aihub && cd aihub
python3 -m venv .venv && .venv/bin/pip install -e .
```

### 1. Hub (the always-on server)

```bash
aihub init hub --listen 10.0.0.1:8765 --workspace /data/aihub/workspace
aihub hub          # or install deploy/aihub-hub.service
```

`init` prints the config path and generates a random `token`. Bind `listen` to a
private address (here, the overlay network); the token protects the
web app, the nodes and `/mcp`. Put a TLS reverse proxy in front of it if you expose it any wider.

`init` also asks whether this machine is your private network's **service node**, i.e. it also runs the
network's join site / graphWAN controller. Answer **no** (the default) for a plain AIHub: nothing about the
network is configured or shown. **Yes** asks for the join site's URL and its backend address, and adds the
Network page. Without a terminal (scripts) it is no unless you pass `--network --join-url … --network-api …`;
`--no-network` skips the question.

Open `http://10.0.0.1:8765` on any device, enter the token, and
"Add to Home Screen" to install it as an app.

### 2. Shared workspace on each device

The workspace is a normal folder on the hub, reachable over SFTP with your existing SSH login:

- **Mac / Windows — Mountain Duck:** New bookmark → SFTP, server `10.0.0.1`, port `22`,
  your SSH user/key, path `/data/aihub/workspace`. Use *Smart Synchronization* so
  files you open are cached offline. Note the mount point
  (for example `/Users/me/Library/Group Containers/…/AIHub` or `~/AIHub` via a symlink, or `A:\` on Windows).
- **Linux:** `rclone mount hub:/data/aihub/workspace ~/AIHub --vfs-cache-mode full --daemon`
  (or `sshfs user@10.0.0.1:/data/aihub/workspace ~/AIHub`).
- **The hub itself:** the workspace is local.

Set that mount point as `workspace` in each node's config. AIHub uses it to turn
"`/Users/me/AIHub/projects/x` on the Mac" into "`A:\projects\x` on Windows" during a handoff.

Keep large git repositories with heavy build output (`node_modules`, `target/`) on local disks
and sync them with git. The shared workspace is for project notes, small projects,
handoffs, uploads and deliverables.

### 3. Node on each machine with agents

```bash
aihub init node --name mac --hub http://10.0.0.1:8765 --token <token> --workspace ~/AIHub
aihub node         # or use the service file for the OS (below)
```

Edit `[presets]` to list the agent commands this machine can start (`claude`, `codex`,
`gemini`, `claude --dangerously-skip-permissions`, …).

| OS | Run at login | TUI agents | GUI agents |
|---|---|---|---|
| macOS | `deploy/com.aihub.node.plist` (LaunchAgent) | `brew install tmux` | Build GUI2TUI; grant Accessibility permission to the process that runs the node |
| Linux | `deploy/aihub-node.service` (systemd user unit) | `tmux` | GUI2TUI `--session desktop` (or `managed` for headless) |
| Windows | `deploy/install-node-windows.ps1` (scheduled task at logon) | Run a second node inside **WSL** with tmux, named e.g. `win-wsl` | GUI2TUI (UI Automation) in the signed-in desktop |

Sessions you start yourself inside tmux are picked up automatically (any `claude`, `codex`,
`gemini`, … process in a pane). Sessions started from AIHub run in detached tmux sessions,
so you can also `tmux attach` to them at the machine.

### 4. GUI agents through GUI2TUI

```bash
git clone https://github.com/Chenhzjs/GUI2TUI && cd GUI2TUI
git checkout agent-isolation-2026-12-05
cargo build --locked --release --bin gui2tui --bin gui2tui-agent
./target/release/gui2tui --session desktop doctor     # must have no FAIL
./target/release/gui2tui --session desktop            # check the app is listed and its input/Send are visible
```

Then in `node.toml`:

```toml
[gui2tui]
bin = "/path/to/GUI2TUI/target/release/gui2tui-agent"
session = "desktop"

[[gui]]
name = "ChatGPT"     # shown in AIHub
app = "ChatGPT"      # application name as GUI2TUI lists it
# Optional regexes on public Accessibility labels, when the defaults don't fit:
# input  = "message|ask"         # which text field is the prompt
# send   = "send|submit"         # the send button
# attach = "attach|upload"       # the attach button (opens the OS file chooser)
```

The app must be running and signed in. AIHub records what you send and the new text
that appears afterwards as the reply. The Screen tab shows all of the app's public text.

### 5. MCP for agents

```bash
# Claude Code
claude mcp add --transport http --scope user aihub http://10.0.0.1:8765/mcp \
  --header "Authorization: Bearer <token>"
```

```toml
# Codex (~/.codex/config.toml)
[mcp_servers.aihub]
url = "http://10.0.0.1:8765/mcp"
bearer_token_env_var = "AIHUB_TOKEN"
```

Then, inside an agent: *"hand this task off to codex on the windows machine"*, or
*"ask the Claude session on mac what it changed in projects/foo"*.

## Using it

- **Projects in the sidebar**: each project with its open-task count; click one to see only its board. With *All projects*,
  the Tasks page is grouped into one collapsible section per project.
- **Dashboard**: the task board (drag cards between Todo / In Progress / Review / Done, or switch to a list), active agents with live
  status, workspace folders and recent handoffs. The **project picker** filters everything; **⌘K / Ctrl K** searches tasks,
  projects, agents, memory and handoffs; the **bell** lists agents that are waiting for your input.
- **Task detail**: title, status, assignee, priority, due date, tags, description, checklist with progress, handoff history,
  comments and activity. **Assign to agent** picks a running session or starts a new one in the project folder.
- **Projects / Memory / Handoffs / Artifacts / Workspace**: views over the matching workspace folders (preview, edit notes, upload).
- **Agents**: every machine and its agent sessions; start a preset agent anywhere.
- **History**: past Claude Code and Codex sessions on every machine (read from their own logs). Open one to read it,
  or **Resume** it: AIHub runs `claude --resume <id>` / `codex resume <id>` in tmux, in the session's original folder,
  using that machine's preset (so your flags apply).
- **Live sessions stay light**: after the first load, a refresh sends only new messages (≈0.5 KB instead of the whole
  conversation), the terminal screen is sent only while you look at it and only when it changed, and older messages
  load when you scroll up (up to 5,000 per session are kept in memory, older ones stay on disk).
- **Chat tab**: the structured conversation from the agent's own log (Claude Code, Codex), or
  sent/received messages for GUI apps. **Screen tab**: the live terminal or the app's text.
- **Composer**: type, paste images, drop files, or tap ＋. Ctrl/⌘+Enter sends.
- **Key row** (tmux): answer the agent's prompts (permission dialogs, menus) with ⏎ Esc ↑ ↓ 1 2 3 y n ^C.
- **+ New**: start a preset agent on any machine in a directory.
- **Handoff**: save this conversation to `handoffs/` and continue it in an existing session or a new agent on any machine.
- **Files**: browse, preview, upload and download the shared workspace.

## How a task gets to Done

A task can carry its own definition of done in `## Acceptance` (separate from the step checklist):

```markdown
## Acceptance
- [ ] The scheduled task "AIHub node" exists on this Windows machine and runs at logon
- [ ] hub: file artifacts/setup-report.md exists
```

1. **Run** (task panel → *Run on agent*, or `assign_task`): the chosen agent is told which machine it is on, gets the
   task and the criteria, and must end with `AIHUB-RESULT: done | blocked | failed`, a reason and evidence. If the
   task cannot be done there (wrong OS, no access, needs a human) it must report *blocked*; that shows as a red badge.
2. **Verify** (automatic after a claimed *done*, or the *Verify* button / `verify_task`): a fresh, separate agent on the
   task's machine checks each criterion without changing anything and answers PASS / FAIL / UNKNOWN with evidence.
   `hub: file <path> exists` is checked by the hub itself.
3. **Decision**: all PASS → Done (✓ *Verified*); any FAIL → back to In Progress with what failed; otherwise Review.
   Agents cannot set `status: done` through MCP (it starts a verification instead). A task set to Done by hand, or by
   editing the file, shows an *Unverified* badge until it passes verification.

Verified example: asking Claude Code on the Linux VPS to check the Windows node reports *blocked*; an agent claiming
"done" anyway is caught by verification (verifier: "this machine is Linux; no schtasks/PowerShell").

## Agents calling agents

`ask_agent` sends a question to an agent (an existing idle session, or a new one started from a preset), waits until
that agent has finished — including background shells it started — and returns its final answer. If the agent stops
at a permission prompt the call returns `needs_input` (and the bell in the web app lights up); after the timeout it
returns `timeout` with whatever was said so far.

Loop protection does not depend on agents behaving well:

- every call gets an id, written into the message the target receives (`[AIHub call c3-8072 from vps/tmux:%7, depth 1/3]`);
  nested calls pass it back as `call_id`, and agents started by AIHub also identify themselves with `X-AIHub-Caller: $AIHUB_CALLER`;
- calls are refused beyond `max_depth`, back into an agent already in the chain, into an agent that is already handling
  a call, or into a busy agent (an agent waiting on its own `ask_agent` call is busy);
- at most `max_concurrent` calls run at once, each with a `timeout`.

Permissions live in `[mcp]` in `hub.toml`: `read`, `send`, `start`, `tasks`, `handoff`, plus which machines (`nodes`)
may be reached. Extra `[[mcp.tokens]]` give an agent or machine narrower rights; they only work on `/mcp`, not the
web app. Live and recent calls are listed on the **Agents** page; the policy is shown in **Settings**.

## Security notes

- One shared token. Bind the hub to a private network. Nodes connect out to the hub;
  they never accept connections.
- A node only does what its config allows: it can start the listed presets and type into or read
  tmux panes and the listed GUI apps. It never runs arbitrary commands sent by the hub.
  Note that typing into an agent is itself powerful, so protect the token.
- Workspace files are served as plain text or downloads with a sandbox CSP, never as active HTML.

## Layout

```
aihub/hub.py          hub: web app, REST, node relay, handoff, MCP
aihub/node.py         node daemon (outbound WebSocket, RPC)
aihub/tmux.py         TUI agents via tmux
aihub/transcripts.py  Claude Code / Codex session-log parsing
aihub/tasks.py        tasks and projects as files in the workspace
aihub/calls.py        ask_agent, loop protection, MCP permissions
aihub/runner.py       run a task on an agent, then verify its acceptance criteria independently
aihub/gui.py          GUI agents via gui2tui-agent
aihub/web/            the PWA (static, no build step)
deploy/               systemd, launchd and Windows scheduled-task setup
tests/test_core.py      unit tests (python -m unittest discover -s tests)
tests/screenshot.py     headless-Chromium screenshots of the web app
tests/fake_chat_gui.py  GTK chat app for validating the GUI path headlessly
AGENTS.md               orientation for AI agents working on this repo (CLAUDE.md imports it)
```
