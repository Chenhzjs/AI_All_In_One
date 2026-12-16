"""GUI agents (ChatGPT app, Claude desktop, Antigravity, ...) through GUI2TUI.

Uses the `gui2tui-agent` JSONL bridge (Accessibility: macOS AX, Windows UIA,
Linux AT-SPI). No pixels, no coordinates: we fill the app's public text input
with `replace_text`, invoke its public "Send" action, and read the app's
public text back. New text that appears after a send is recorded as the reply.

Everything app-specific is a regex in config, with generic defaults:

  [[gui]]
  name = "ChatGPT"          # label in AIHub
  app = "ChatGPT"           # GUI2TUI application name
  input = "message|prompt|ask"   # optional: regex on the input field's label
  input_multiline = true         # optional: require a multiline composer
  input_empty_value = "\\n"     # optional: exact line break reported for an empty composer
  send = "send|submit"           # optional: regex on the send button's label
  attach = "attach|upload|add files"  # optional: regex for the attach button
  required_text = "visible line unique to the conversation"  # optional: guard text-only access
  codex_thread = "native Codex thread ID"  # optional: verify delivery and read replies from its rollout
  recover_codex_exchanges = [{call_id = "...", turn_id = "...", prompt_sha256 = "..."}]  # optional: verified history
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import difflib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import string
import subprocess
import time

from . import transcripts

log = logging.getLogger("aihub.gui")

DEFAULT_SEND = r"\b(send|submit)\b|发送|提交"
DEFAULT_ATTACH = r"attach|upload|add (photos|files|attachment)|附件|上传"
DEFAULT_OPEN = r"^(open|choose|select|upload|insert|打开|选择|上传)\b"
DEFAULT_CANCEL = r"^(cancel|取消)\b"
FILE_FIELD = re.compile(r"^(file ?name|name|location|path|文件名|名称)\b", re.I)
TEXT_ROLES = {"text", "paragraph", "label", "static", "heading", "section", "document web", "article",
              "list item", "block quote", "statictext", "textarea", "document", "cell", "code", "static text"}


VALUE_ROLES = {"slider", "scrollbar", "scroll bar", "progressbar", "progress bar", "spinbutton", "spin button"}
VERIFIED_SEND_TIMEOUT = 20
CODEX_MARKDOWN_ESCAPE = re.compile(r"\\([" + re.escape(string.punctuation) + r"\n])")
DESKTOP_TUI_NAV_ACTIONS = frozenset({
    "next_control", "previous_control", "scroll_up", "scroll_down", "open_actions", "close_commands",
    "open_reader", "close_reader", "next_region", "previous_region",
})


class BridgeTimeout(RuntimeError):
    pass


class BridgeObservationChanged(RuntimeError):
    pass


class BridgeOperationError(RuntimeError):
    def __init__(self, message: str, delivery: str | None):
        super().__init__(message)
        self.delivery = delivery


class Bridge:
    """One long-lived gui2tui-agent process bound to one application."""

    def __init__(self, binary: str, session: str, app: str, extra: list[str]):
        self.argv = [binary, "--app", app] + (["--session", session] if session else []) + extra
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()

    async def _ensure(self):
        if self.proc and self.proc.returncode is None:
            return
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=256 * 1024 * 1024, **options)

    async def call(self, req: dict, timeout: float = 60) -> dict:
        await self._ensure()
        self.proc.stdin.write((json.dumps(req) + "\n").encode())
        await self.proc.stdin.drain()
        try:
            line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
        except asyncio.TimeoutError:
            self.proc.kill()
            raise BridgeTimeout(f"gui2tui-agent timed out during {req['command']}") from None
        if not line:
            self.proc = None
            raise RuntimeError("gui2tui-agent exited (is the app running and accessible?)")
        return json.loads(line)

    async def observe(self, *, timeout: float = 60) -> dict:
        r = await self.call({"command": "observe"}, timeout=timeout)
        if not r.get("ok", True) or "observation" not in r:
            raise RuntimeError(f"observe failed: {r.get('error') or r}")
        return r["observation"]

    async def observe_tui_text(self) -> dict:
        return await self._tui_view({"command": "observe_tui_text"})

    async def navigate_tui(self, observation_id: int, action: str) -> dict:
        return await self._tui_view({"command": "tui_navigate", "observation_id": observation_id, "action": action})

    async def _tui_view(self, request: dict) -> dict:
        result = await self.call({**request, "width": 110, "height": 28}, timeout=20)
        if not result.get("ok") or not isinstance((result.get("tui_view") or {}).get("text"), str):
            raise RuntimeError(result.get("error") or "GUI2TUI returned no terminal view")
        return result

    async def execute(self, obs: dict, op: dict, parameter=None) -> dict:
        req = {"command": "execute", "observation_id": obs["observation_id"], "operation_id": op["id"]}
        if parameter is not None:
            req["parameter"] = parameter
        r = await self.call(req)
        if r.get("ok") is False:
            delivery = r.get("delivery")
            reason = r.get("error") or r.get("reason")
            error = f"{op.get('kind')} {op.get('label')!r} failed (delivery={delivery}): {reason}"
            if delivery == "not_attempted" and reason == "Target changed while deciding (node.states); observe again":
                raise BridgeObservationChanged(error)
            raise BridgeOperationError(error, delivery)
        return r


def text_lines(obs: dict, exclude: set[int] = frozenset()) -> list[str]:
    """Flatten the app's public text in document order, skipping input fields and chrome."""
    nodes = obs.get("nodes", [])
    editable = {o["target"] for o in obs.get("operations", []) if o.get("kind") == "replace_text"}
    out = []
    for n in nodes:
        if n["id"] in exclude or n["id"] in editable or n.get("redacted") or n.get("role", "").lower() in VALUE_ROLES:
            continue
        val = n.get("value") or ""
        if not val and n.get("role", "").lower() in TEXT_ROLES:
            val = n.get("label") or ""
        val = val.strip()
        if val:
            out.append(val)
    return out


def conversation_observation(obs: dict, markers: str | tuple[str, ...]) -> dict:
    """Limit a guarded session to the one document with visible transcript evidence."""
    if isinstance(markers, str):
        markers = (markers,)
    expected = {" ".join(marker.split()) for marker in markers}
    nodes = {n["id"]: n for n in obs["nodes"]}
    editable = {op["target"] for op in obs["operations"] if op["kind"] == "replace_text"}

    def document_of(node: dict, *, for_marker: bool = False) -> int | None:
        parent = nodes.get(node.get("parent"))
        while parent is not None:
            role = parent.get("role", "").lower()
            if role in {"document", "document web"}:
                return parent["id"]
            if role in {"navigation", "link", "button", "tab", "tab list", "tree item",
                        "menu", "menu bar", "menu item"}:
                return None
            if for_marker and role in {"toolbar", "tool bar"}:
                return None
            parent = nodes.get(parent.get("parent"))
        return None

    documents: dict[int, set[str]] = {}
    eligible = 0
    for node in nodes.values():
        if node["id"] in editable or node.get("redacted") or node.get("partial"):
            continue
        if node.get("role", "").lower() not in {"text", "paragraph", "static text", "statictext", "static"}:
            continue
        if not {"Showing", 'Other("showing")'}.intersection(node.get("states", ())):
            continue
        if node.get("value_complete") is False:
            continue
        document = document_of(node, for_marker=True)
        if document is None:
            continue
        eligible += 1
        content = node.get("value") or node.get("label") or ""
        matched = {" ".join(line.split()) for line in content.splitlines()} & expected
        if matched:
            documents.setdefault(document, set()).update(matched)
    if len(documents) != 1:
        raise RuntimeError(
            "The conversation marker is missing or ambiguous in the visible document "
            f"({eligible} eligible text nodes, {len(documents)} matching documents)"
        )

    document, matched = next(iter(documents.items()))
    scoped = [node for node in nodes.values() if document_of(node) == document]
    ids = {node["id"] for node in scoped}
    operations = [op for op in obs["operations"] if op["target"] in ids]
    return {**obs, "nodes": scoped, "operations": operations, "conversation_match": (document, matched)}


def _tui_public_observation(document: dict) -> dict:
    """Use the complete text attached to the rendered view for conversation proof."""
    payloads = {item["source"]: item["read"] for item in document.get("text_payloads", [])}
    nodes = []
    for node in document["nodes"]:
        payload = payloads.get(node["id"], {})
        if not node.get("boundary_only") and node.get("text_input_kind") != "Password":
            if payload.get("status") == "complete":
                node = {**node, "value": payload["text"], "value_complete": True}
            nodes.append(node)
    ids = {node["id"] for node in nodes}
    return {**document, "nodes": nodes,
            "operations": [op for op in document["operations"] if op.get("agent_invocable") and op["target"] in ids]}


def composer_problem(node: dict, empty_value: str = "") -> str | None:
    value = node.get("value")
    if not isinstance(value, str) or node.get("value_complete") is False:
        return "The composer text is unavailable through Accessibility."
    if value == "" or (value == empty_value and node.get("value_complete") is True):
        return None
    if all(c.isspace() or c in "\u200b\u200c\u200d\u2060\ufeff" for c in value):
        codes = ", ".join(f"U+{ord(c):04X}" for c in sorted(set(value))[:8])
        return f"The composer exposes {len(value)} spacing or invisible characters ({codes})."
    if value == node.get("label"):
        return "The composer value matches its accessibility label."
    return "The composer contains text."


def _parent_ids(nodes: dict[int, dict], node_id: int):
    parent = nodes.get(nodes[node_id].get("parent"))
    while parent is not None:
        yield parent["id"]
        parent = nodes.get(parent.get("parent"))


def _codex_echo_matches(observed: str, sent: str) -> bool:
    """Compare Codex's Markdown serialization with the original plain-text draft."""
    if observed.strip() == sent.strip():
        return True
    decoded = CODEX_MARKDOWN_ESCAPE.sub(r"\1", observed).strip()
    if decoded == sent.strip():
        return True
    # A single space at the end of a prose line is a soft break in the editor.
    return decoded == re.sub(r"(?<=\S) \n(?=\S)", " ", sent).strip()


def new_text(before: list[str], after: list[str], sent: str) -> str:
    """Text present after the send that was not there before (minus our own prompt)."""
    sm = difflib.SequenceMatcher(None, before, after, autojunk=False)
    added = [t for tag, _, _, j1, j2 in sm.get_opcodes() if tag in ("insert", "replace") for t in after[j1:j2]]
    sent_s = sent.strip()
    # drop the app's echo of our own message (possibly with a short "You:" style prefix)
    fresh = [t for t in added if not (sent_s and sent_s in t and len(t) <= len(sent_s) + 24)]
    return "\n\n".join(fresh)


class GuiAgent:
    def __init__(self, spec: dict, binary: str, session: str, extra: list[str]):
        self.name = spec["name"]
        self.spec = spec
        self.required_text = (spec.get("required_text") or "").strip()
        self.input_empty_value = spec.get("input_empty_value", "")
        if self.input_empty_value not in ("", "\n", "\r\n"):
            raise ValueError("input_empty_value must be empty or one line break")
        self.codex_thread = spec.get("codex_thread") or None
        if self.codex_thread and not self.required_text:
            raise ValueError(f"{self.name}: codex_thread requires a visible conversation marker")
        self.conversation_id = (hashlib.sha256(f"aihub-codex-conversation\0{self.codex_thread}".encode()).hexdigest()
                                if self.codex_thread else None)
        self.bridge = Bridge(binary, session, spec.get("app", self.name), extra)
        tui_extra = extra if "--spatial-tui" in extra else [*extra, "--spatial-tui"]
        self.tui_bridge = Bridge(binary, session, spec.get("app", self.name), tui_extra)
        self._draft_review = None
        self._tui_publication = None
        self._tui_capture: asyncio.Task | None = None
        self._tui_operation_count = 0
        self.messages = self._recover_codex_exchanges(self.codex_thread) if self.codex_thread else []
        self.status = "idle"
        self.last_screen = ""
        self._last_inspection = float("-inf")
        self._watch: asyncio.Task | None = None

    def _recover_codex_exchanges(self, thread: str) -> list[dict]:
        recoveries = self.spec.get("recover_codex_exchanges", [])
        if not isinstance(recoveries, list):
            log.warning("%s: recover_codex_exchanges must be a list", self.name)
            recoveries = []
        if legacy := self.spec.get("recover_codex_exchange"):
            recoveries = [legacy, *recoveries]
        verified = {}
        for recovery in recoveries:
            if not isinstance(recovery, dict):
                log.warning("%s: a Codex exchange recovery entry must be a table", self.name)
                continue
            call_id = recovery.get("call_id")
            if isinstance(call_id, str) and call_id in verified:
                continue
            try:
                exchange = transcripts.recover_codex_exchange(thread, **recovery)
            except (OSError, RuntimeError, TypeError, ValueError) as error:
                log.warning("%s: Codex exchange recovery failed (%s)", self.name, error)
            else:
                verified[call_id] = exchange
                log.info("%s: Recovered completed Codex exchange %s", self.name, call_id)
        exchanges = sorted(verified.values(), key=lambda exchange: exchange[0].get("ts") or exchange[1].get("ts") or "")
        return [message for exchange in exchanges for message in exchange]

    def _re(self, key: str, default: str):
        return re.compile(self.spec.get(key) or default, re.I)

    async def _observe(self, markers: tuple[str, ...] = (), *, timeout: float = 60) -> dict:
        obs = await self.bridge.observe(timeout=timeout)
        if self.required_text:
            return conversation_observation(obs, (*markers, self.required_text))
        return obs

    def _find_input(self, obs: dict, *, exact_value: str | None = None) -> dict:
        ops = [o for o in obs["operations"] if o.get("kind") == "replace_text"]
        if not ops:
            raise RuntimeError(f"{self.name}: no editable text field is exposed through Accessibility")
        nodes = {n["id"]: n for n in obs["nodes"]}
        if self.spec.get("input"):
            rx = self._re("input", "")
            matched = [o for o in ops if any(rx.search(label) for label in (
                nodes.get(o["target"], {}).get("label") or "",
                nodes.get(o["target"], {}).get("description") or "",
                o.get("label") or "",
            ))]
            ops = matched if self.required_text else matched or ops
        if self.spec.get("input_multiline"):
            ops = [op for op in ops if op.get("multiline") is True]
            if not ops:
                raise RuntimeError(f"{self.name}: no configured multiline input in the conversation")
        if exact_value is not None:
            ops = [op for op in ops if nodes[op["target"]].get("value_complete") is not False
                   and nodes[op["target"]].get("value") == exact_value]
            if not ops:
                raise RuntimeError(f"{self.name}: no configured input exposes the exact composed text")
        if self.required_text:
            if len(ops) == 1:
                return ops[0]
            paired, send_controls = self._input_in_send_region(obs, ops)
            if paired is not None:
                return paired
            raise RuntimeError(
                f"{self.name}: could not identify a unique message input in the verified conversation "
                f"({len(ops)} editable candidates, {send_controls} visible Send controls)"
            )
        focused = [o for o in ops if any("Focus" in s for s in nodes.get(o["target"], {}).get("states", []))]
        multi = [o for o in ops if o.get("multiline")]
        return (focused or multi or ops)[-1]

    def _input_in_send_region(self, obs: dict, inputs: list[dict]) -> tuple[dict | None, int]:
        """Pair a composer and Send control through a shared region inside the document."""
        nodes = {node["id"]: node for node in obs["nodes"]}
        input_parents = {op["target"]: set(_parent_ids(nodes, op["target"])) for op in inputs}
        rx = self._re("send", DEFAULT_SEND)
        pairs = []
        send_controls = 0
        for button in nodes.values():
            if button.get("role", "").lower() != "button" or button.get("redacted") or button.get("partial"):
                continue
            if not {"Showing", 'Other("showing")'}.intersection(button.get("states", ())):
                continue
            name = " ".join(filter(None, (button.get("label"), button.get("description"))))
            if not rx.search(name):
                continue
            send_controls += 1
            for parent in _parent_ids(nodes, button["id"]):
                fields = [op for op in inputs if parent in input_parents[op["target"]]]
                if fields:
                    if len(fields) == 1:
                        pairs.append({**fields[0], "send_target": button["id"]})
                    break
        return (pairs[0] if len(pairs) == 1 else None), send_controls

    def _find_action(self, obs: dict, key: str, default: str) -> dict | None:
        """Pick an action whose target's own public name (or description) matches the regex."""
        rx = self._re(key, default)
        nodes = {n["id"]: n for n in obs["nodes"]}

        def name(o):
            n = nodes.get(o.get("target"), {})
            return " ".join(filter(None, [n.get("label"), n.get("description")])) or (o.get("label") or "").split(" [")[0]

        ops = [o for o in obs["operations"] if o.get("kind") == "action" and rx.search(name(o))]
        if self.required_text and len(ops) > 1:
            raise RuntimeError(f"{self.name}: ambiguous {key} action in the configured conversation")
        return ops[-1] if ops else None

    def _find_composer_send(self, obs: dict, field: dict) -> dict:
        """Resolve a visible button activation in the confirmed composer's own region."""
        nodes = {node["id"]: node for node in obs["nodes"]}
        rx = self._re("send", DEFAULT_SEND)
        candidates = []
        for op in obs["operations"]:
            if op.get("kind") != "action" or (op.get("name") or "").lower() not in {"press", "click", "activate"}:
                continue
            button = nodes[op["target"]]
            if field.get("send_target", button["id"]) != button["id"]:
                continue
            if button.get("role", "").lower() != "button" or button.get("redacted") or button.get("partial"):
                continue
            states = set(button.get("states", ()))
            if not states.intersection({"Showing", 'Other("showing")'}) or 'Other("disabled")' in states:
                continue
            if rx.search(" ".join(filter(None, (button.get("label"), button.get("description"))))):
                candidates.append(op)
        if not candidates:
            raise RuntimeError("no visible Send button exposes an activation")
        if len(candidates) == 1:
            return candidates[0]
        parents = {op["target"]: set(_parent_ids(nodes, op["target"])) for op in candidates}
        for ancestor in _parent_ids(nodes, field["target"]):
            nearby = [op for op in candidates if ancestor in parents[op["target"]]]
            if len(nearby) == 1:
                return nearby[0]
            if nearby:
                break
        raise RuntimeError(
            f"ambiguous Send action ({len(candidates)} activations on {len(parents)} visible buttons)"
        )

    async def _inspect_message_input(self) -> str:
        async with self.bridge.lock:
            try:
                native = await asyncio.to_thread(transcripts.follow_codex_thread, self.codex_thread)
                markers = await asyncio.to_thread(transcripts.recent_codex_user_lines, native)
                obs = await self.bridge.observe()
            except Exception as error:
                log.warning("%s: read-only desktop check failed: %s", self.name, error)
                return "Desktop check could not read the native conversation."
            try:
                scoped = conversation_observation(obs, (*markers, self.required_text))
                field = self._find_input(scoped)
            except RuntimeError as error:
                return f"Desktop check: {error}"
            node = next(n for n in scoped["nodes"] if n["id"] == field["target"])
            problem = composer_problem(node, self.input_empty_value)
            if problem:
                return f"Desktop check: conversation and input identified. {problem}"
            return "Desktop check: conversation and empty message input identified."

    async def desktop_tui_read(self) -> dict:
        """Return the live window viewport only for the user's open desktop panel."""
        if self._tui_operation_count:
            return {"status": "deferred", "stale": True, "reason": "operation"}
        capture = self._tui_capture
        if capture is None or capture.done():
            capture = asyncio.create_task(self._capture_tui())
            capture.add_done_callback(self._tui_capture_finished)
            self._tui_capture = capture
        elif self._tui_publication is not None:
            return {"status": "deferred", "stale": True, "reason": "refresh"}
        return await asyncio.shield(capture)

    def _tui_capture_finished(self, task: asyncio.Task) -> None:
        # A browser may leave while this shared read is in progress.
        if not task.cancelled():
            task.exception()
        if self._tui_capture is task:
            self._tui_capture = None

    async def _capture_tui(self) -> dict:
        async with self.tui_bridge.lock:
            if self._tui_operation_count:
                return {"status": "deferred", "stale": True, "reason": "operation"}
            return await self._read_tui_locked()

    @asynccontextmanager
    async def _desktop_operator(self):
        self._tui_operation_count += 1
        try:
            yield
        finally:
            self._tui_operation_count -= 1

    async def _tui_markers(self) -> tuple[str, ...]:
        if not self.codex_thread:
            return ()
        native = await asyncio.to_thread(transcripts.follow_codex_thread, self.codex_thread)
        return await asyncio.to_thread(transcripts.recent_codex_user_lines, native, include_assistant=True)

    async def _read_tui_locked(self) -> dict:
        markers = await self._tui_markers()
        result = await self.tui_bridge.observe_tui_text()
        return self._publish_tui(result, markers)

    def _publish_tui(self, result: dict, markers: tuple[str, ...]) -> dict:
        document, view = result["observation"], result["tui_view"]
        text = view["text"]
        actions = [action for action in (view.get("navigation_tools") or {}).get("actions", [])
                   if action in DESKTOP_TUI_NAV_ACTIONS]
        previous = self._tui_publication
        self._tui_publication = None
        witnesses = set()
        draft = None
        sendable = False
        binding_warning = ""
        if self.required_text:
            try:
                obs = conversation_observation(_tui_public_observation(document), (*markers, self.required_text))
            except RuntimeError:
                binding_warning = "This window is live. Editing and sending require the bound conversation to be visible."
            else:
                _, witnesses = obs["conversation_match"]
                try:
                    if self.codex_thread and self.status == "idle":
                        field = self._find_input(obs)
                        composer = next(n for n in obs["nodes"] if n["id"] == field["target"])
                        if composer.get("value_complete") is True and isinstance(composer.get("value"), str):
                            draft = composer["value"]
                            if draft.strip():
                                self._find_composer_send(obs, field)
                                sendable = True
                except RuntimeError:
                    pass
        now = time.monotonic()
        focused, palette, reader = (view.get(key) or {} for key in ("focused", "palette", "reader"))
        # A new G2T frame changes feedback counters even when the same control is selected.
        identity = (document.get("session"), document.get("generation"), document.get("interaction_scope"),
                    focused.get("target"), focused.get("label"), view.get("current_region_public_sources"),
                    palette.get("mode"), palette.get("path"), palette.get("selected_index"), palette.get("selected_label"),
                    reader.get("root"), reader.get("mode"), reader.get("position"), reader.get("line_offset"),
                    draft, tuple(actions), bool(witnesses))
        if (previous and previous["identity"] == identity and previous["until"] > now
                and (not witnesses or previous["witnesses"].intersection(witnesses))):
            view_id = previous["id"]
            until = previous["until"]
        else:
            view_id = secrets.token_hex(16)
            until = now + 90
        self._tui_publication = {"id": view_id, "until": until, "identity": identity, "draft": draft,
                                 "actions": actions, "observation_id": document.get("observation_id"),
                                 "witnesses": witnesses}
        reply = {"text": text, "actions": actions, "view_id": view_id, "captured_at": time.time(),
                 "can_edit": draft is not None, "can_submit": sendable}
        if binding_warning:
            reply["binding_warning"] = binding_warning
        if draft is not None:
            reply["draft"] = draft
            reply["draft_empty"] = draft in ("", self.input_empty_value)
        review = self._draft_review
        if sendable:
            if not review or review["draft"] != draft or not review["witnesses"].intersection(witnesses) or review["until"] <= now:
                review = {"id": secrets.token_hex(16), "draft": draft, "witnesses": witnesses, "until": now + 90}
            reply["review_id"] = review["id"]
        self._draft_review = review if sendable else None
        return reply

    def _current_tui(self, view_id: str) -> dict | None:
        current = self._tui_publication
        if current and current["id"] == view_id and current["until"] > time.monotonic():
            return current
        return None

    async def desktop_tui_navigate(self, action: str, view_id: str) -> dict:
        async with self._desktop_operator(), self.tui_bridge.lock:
            current = self._current_tui(view_id)
            if not current or action not in current["actions"] or current["observation_id"] is None:
                return {"status": "conflict", "error": "The desktop view changed. Refresh it and try again."}
            self._tui_publication = None
            try:
                result = await self.tui_bridge.navigate_tui(current["observation_id"], action)
                frame = self._publish_tui(result, await self._tui_markers())
                status = (result.get("navigation") or {}).get("status")
                if action == "open_reader" and status in {"unavailable", "ambiguous"}:
                    frame["navigation_note"] = "This region has no single readable document. Select a different region."
                elif status == "no_progress":
                    frame["navigation_note"] = "The selected view did not move."
                return frame
            except RuntimeError as error:
                return {"status": "conflict", "error": str(error)}

    async def desktop_tui_draft(self, draft: str, view_id: str) -> dict:
        async with self._desktop_operator(), self.bridge.lock, self.tui_bridge.lock:
            current = self._current_tui(view_id)
            if self.status != "idle" or not current or current["draft"] is None:
                return {"status": "conflict", "error": "The desktop draft changed or the agent is busy. Review it again."}
            self._tui_publication = None
            self._draft_review = None
            try:
                markers = await self._tui_markers()
                obs = await self._observe(markers)
                _, witnesses = obs["conversation_match"]
                if not current["witnesses"].intersection(witnesses):
                    raise RuntimeError("The verified conversation changed before editing.")
                field = self._find_input(obs, exact_value=current["draft"])
                composer = next(n for n in obs["nodes"] if n["id"] == field["target"])
                if composer.get("value_complete") is not True:
                    raise RuntimeError("The current draft could not be read in full.")
            except RuntimeError as error:
                return {"status": "conflict", "error": str(error)}
            expected = draft if draft else self.input_empty_value
            try:
                result = await self.bridge.execute(obs, field, expected)
            except BridgeObservationChanged as error:
                return {"status": "conflict", "error": str(error)}
            except BridgeOperationError as error:
                if error.delivery == "not_attempted":
                    return {"status": "conflict", "error": str(error)}
                return {"status": "unknown", "error": "The draft update was not confirmed. Refresh the desktop view."}
            except Exception:
                return {"status": "unknown", "error": "The draft update was not confirmed. Refresh the desktop view."}
            receipt = result.get("receipt") or {}
            if receipt.get("effect") != "confirmed" or (receipt.get("readback") or {}).get("text") != expected:
                return {"status": "unknown", "error": "The draft update was not confirmed. Refresh the desktop view."}
            try:
                return await self._read_tui_locked()
            except RuntimeError:
                return {"status": "unknown", "error": "The draft was written, but the desktop view could not be refreshed."}

    async def desktop_tui_submit(self, draft: str, review_id: str) -> dict:
        if not self.codex_thread:
            raise ValueError("This session has no bound desktop TUI.")
        async with self._desktop_operator(), self.bridge.lock, self.tui_bridge.lock:
            review = self._draft_review
            if (self.status != "idle" or not review or review["id"] != review_id
                    or review["draft"] != draft or review["until"] <= time.monotonic()):
                return {"status": "conflict", "error": "Review the current desktop draft again before sending."}
            self._draft_review = None
            try:
                native = await asyncio.to_thread(transcripts.follow_codex_thread, self.codex_thread)
                markers = await asyncio.to_thread(transcripts.recent_codex_user_lines, native, include_assistant=True)
                obs = await self._observe(markers)
                match = obs["conversation_match"]
                if not review["witnesses"].intersection(match[1]):
                    raise RuntimeError("The verified conversation changed before sending.")
                field = self._find_input(obs, exact_value=draft)
                composer = next(n for n in obs["nodes"] if n["id"] == field["target"])
                if composer.get("value_complete") is not True:
                    raise RuntimeError("The current draft could not be read in full.")
                receipt = await self._submit_verified_draft(draft, match, markers, native)
            except Exception as error:
                if self.status == "idle":
                    return {"status": "conflict", "error": str(error)}
                return {"status": "unknown", "error": "The send outcome is unknown. Check the original conversation."}
            if (receipt.get("receipt") or {}).get("accepted") is not True:
                return {"status": "unknown", "error": "The send outcome is unknown. Check the original conversation."}
            return {"ok": True}

    async def read(self, since=None, before=None, limit=300, screen=None, screen_hash="") -> dict:
        if self.codex_thread is None and screen is not False:
            async with self.bridge.lock:
                obs = await self._observe()
            self.last_screen = "" if self.required_text else "\n".join(text_lines(obs))
        elif screen and self.status == "idle" and time.monotonic() - self._last_inspection >= 8:
            self._last_inspection = time.monotonic()
            report = await self._inspect_message_input()
            if report != self.last_screen:
                log.info("%s: %s", self.name, report)
            self.last_screen = report
        h = hashlib.md5(self.last_screen.encode()).hexdigest()[:12]
        return {"session": self.info(), "screen": self.last_screen if screen is not False and h != screen_hash else None,
                "screen_hash": h, "state": self.state(),
                "title": None, "transcript": None,
                **transcripts.page(self.messages, 0, since=since, before=before, limit=limit)}

    async def _attach_one(self, path: str) -> None:
        obs = await self.bridge.observe()
        btn = self._find_action(obs, "attach", DEFAULT_ATTACH)
        if not btn:
            raise RuntimeError("no attach button is exposed")
        await self.bridge.execute(obs, btn)
        for _ in range(20):  # wait for the OS file chooser
            await asyncio.sleep(0.5)
            obs = await self.bridge.observe()
            nodes = {n["id"]: n for n in obs["nodes"]}
            fields = [o for o in obs["operations"] if o.get("kind") == "replace_text"
                      and FILE_FIELD.search(nodes.get(o["target"], {}).get("label")
                                            or (o.get("label") or "").split(" [")[0])]
            if fields and self._find_action(obs, "open", DEFAULT_OPEN):
                break
        else:
            raise RuntimeError("the file chooser exposes no file-name field")
        await self.bridge.execute(obs, fields[-1], path)
        obs = await self.bridge.observe()
        await self.bridge.execute(obs, self._find_action(obs, "open", DEFAULT_OPEN))
        await asyncio.sleep(1.5)
        obs = await self.bridge.observe()
        if self._find_action(obs, "open", DEFAULT_OPEN) and self._find_action(obs, "cancel", DEFAULT_CANCEL):
            raise RuntimeError("the file chooser did not accept the file")

    async def _attach(self, paths: list[str]) -> list[str]:
        """Best effort: Attach button -> OS file chooser -> type path -> Open. Returns warnings."""
        warnings = []
        for path in paths:
            try:
                await self._attach_one(path)
            except Exception as e:
                warnings.append(f"could not attach {os.path.basename(path)} ({e}); it is saved at {path}")
                try:  # leave the app usable
                    obs = await self.bridge.observe()
                    cancel = self._find_action(obs, "cancel", DEFAULT_CANCEL)
                    if cancel:
                        await self.bridge.execute(obs, cancel)
                except Exception:
                    pass
        return warnings

    async def _wait_for_verified_send(
        self, text: str, match: tuple[int, set[str]], markers: tuple[str, ...], timeout: float = VERIFIED_SEND_TIMEOUT,
    ) -> tuple[dict, dict]:
        deadline = time.monotonic() + timeout
        detail = "no complete observation was returned"
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                obs = await self._observe(markers, timeout=remaining)
            except BridgeTimeout as error:
                detail = f"{detail}. The final read timed out ({error})"
                break
            document, matched = obs["conversation_match"]
            if document != match[0] or not matched.intersection(match[1]):
                raise RuntimeError(f"{self.name}: conversation evidence changed; send was not attempted")
            try:
                field = self._find_input(obs, exact_value=text)
                button = self._find_composer_send(obs, field)
            except RuntimeError as error:
                detail = str(error)
            else:
                if time.monotonic() < deadline:
                    return obs, button
            await asyncio.sleep(min(0.15, max(0, deadline - time.monotonic())))
        raise RuntimeError(
            f"Could not confirm the composed text and Send action before timeout ({detail}); send was not attempted"
        )

    async def _compose(self, obs: dict, markers: tuple[str, ...], text: str) -> dict:
        if not self.required_text:
            await self.bridge.execute(obs, self._find_input(obs), text)
            return obs
        document, witnesses = obs["conversation_match"]
        for attempt in range(3):
            field = self._find_input(obs)
            composer = next(node for node in obs["nodes"] if node["id"] == field["target"])
            problem = composer_problem(composer, self.input_empty_value)
            if problem:
                raise RuntimeError(f"{self.name}: {problem}")
            try:
                composed = await self.bridge.execute(obs, field, text)
            except BridgeObservationChanged:
                if attempt == 2:
                    raise
                obs = await self._observe(markers, timeout=10)
                current_document, matched = obs["conversation_match"]
                if current_document != document or not witnesses.intersection(matched):
                    raise RuntimeError(f"{self.name}: conversation evidence changed before writing")
            else:
                receipt = composed.get("receipt") or {}
                if receipt.get("effect") != "confirmed" or (receipt.get("readback") or {}).get("text") != text:
                    raise RuntimeError(f"{self.name}: could not verify the composed text; send was not attempted")
                return obs

    async def _submit_verified_draft(
        self, text: str, match: tuple[int, set[str]], markers: tuple[str, ...], native: transcripts.Transcript | None,
    ) -> dict:
        deadline = time.monotonic() + VERIFIED_SEND_TIMEOUT
        for attempt in range(3):
            obs, button = await self._wait_for_verified_send(text, match, markers, deadline - time.monotonic())
            if native is not None:
                self.status = "waiting"
            try:
                return await self.bridge.execute(obs, button)
            except BridgeObservationChanged:
                if native is not None:
                    self.status = "idle"
                if attempt == 2 or time.monotonic() >= deadline:
                    raise
            finally:
                if native is not None and self.status == "waiting":
                    # A failed RPC may follow delivery. Keep watching without invoking again.
                    self._watch = asyncio.create_task(self._collect_codex_reply(native, text))

    async def send(self, text: str, paths: list[str], submit: bool = True) -> dict:
        if self.required_text and paths:
            raise RuntimeError(f"{self.name}: the configured conversation accepts text only")
        if self.codex_thread and (not submit or not text.strip()):
            raise RuntimeError(f"{self.name}: a bound Codex conversation requires a nonempty submitted message")
        async with self.bridge.lock:
            if self.codex_thread and self.status != "idle":
                raise RuntimeError(f"{self.name}: check the previous send before sending again")
            native = (await asyncio.to_thread(transcripts.follow_codex_thread, self.codex_thread)
                      if self.codex_thread else None)
            markers = await asyncio.to_thread(transcripts.recent_codex_user_lines, native) if native else ()
            warnings = await self._attach(paths) if paths else []
            obs = await self._compose(await self._observe(markers), markers, text)
            before = text_lines(obs)
            if submit and self.required_text:
                receipt = await self._submit_verified_draft(text, obs["conversation_match"], markers, native)
                if (receipt.get("receipt") or {}).get("accepted") is not True:
                    raise RuntimeError(f"{self.name}: send outcome is unknown. Check the original conversation.")
            elif submit:
                obs = await self._observe(markers)
                btn = self._find_action(obs, "send", DEFAULT_SEND)
                if not btn:
                    raise RuntimeError(f"{self.name}: text was entered but no Send action is exposed "
                                       "(set `send = \"<regex>\"` for this app)")
                await self.bridge.execute(obs, btn)
            if native is not None:
                return {"ok": True, "files": paths, "warnings": warnings}
        self.messages.append({"role": "user", "text": text + "".join(f"\n[file] {p}" for p in paths),
                              "ts": _now()})
        if submit:
            if self._watch and not self._watch.done():
                self._watch.cancel()
            self._watch = asyncio.create_task(self._collect_reply(before, text))
        return {"ok": True, "files": paths, "warnings": warnings}

    async def _collect_codex_reply(self, transcript: transcripts.Transcript, sent: str,
                                   timeout: float = 600) -> None:
        """Publish only a matching prompt and replies from the configured native thread."""
        deadline = time.monotonic() + timeout
        cursor = 0
        confirmed = False
        try:
            while time.monotonic() < deadline:
                messages = await asyncio.to_thread(transcript.refresh)
                first = cursor - transcript.base
                if first < 0:
                    break
                for message in messages[first:]:
                    if not confirmed:
                        if message["role"] == "user" and _codex_echo_matches(message["text"], sent):
                            confirmed = True
                            self.messages.append({**message, "text": sent})
                        continue
                    if message["role"] == "user":
                        self.status = "unknown"
                        return
                    if message["role"] == "assistant":
                        self.messages.append(message)
                        if message.get("phase") == "final_answer":
                            self.status = "idle"
                            return
                cursor = transcript.base + len(messages)
                await asyncio.sleep(1)
        except Exception as error:
            log.warning("%s: native reply capture failed: %s", self.name, error)
        self.status = "unknown"

    async def _collect_reply(self, before: list[str], sent: str, timeout: float = 600) -> None:
        """Poll until the app's text stops changing, then record the new text as the reply."""
        self.status = "waiting"
        start, last, stable = time.time(), None, 0
        try:
            while time.time() - start < timeout:
                await asyncio.sleep(2.5)
                async with self.bridge.lock:
                    obs = await self._observe()
                cur = new_text(before, text_lines(obs), sent)
                stable = stable + 1 if (cur and cur == last) else 0
                last = cur
                if stable >= 2:
                    break
            if last:
                self.messages.append({"role": "assistant", "text": last, "ts": _now()})
        except Exception as e:
            log.warning("%s: reply capture failed: %s", self.name, e)
        finally:
            self.status = "idle"

    def state(self) -> str:
        return {"waiting": "busy", "unknown": "attention"}.get(self.status, "idle")

    def info(self) -> dict:
        info = {"id": "gui:" + self.name, "kind": "gui", "name": self.name, "agent": self.name,
                "is_agent": True, "cwd": "", "attached": False, "activity": 0, "status": self.status,
                "state": self.state(), "desktop_tui": True}
        if self.conversation_id is not None:
            info["conversation_id"] = self.conversation_id
        return info


class GuiDriver:
    def __init__(self, cfg: dict, specs: list[dict]):
        binary = cfg.get("bin") or "gui2tui-agent"
        binary = shutil.which(os.path.expanduser(binary)) or os.path.expanduser(binary)
        self.agents = {s["name"]: GuiAgent(s, binary, cfg.get("session", "desktop"), list(cfg.get("args") or []))
                       for s in specs}

    def names(self) -> list[str]:
        return sorted(self.agents)

    def list(self) -> list[dict]:
        return [a.info() for a in self.agents.values()]

    def _get(self, name: str) -> GuiAgent:
        if name not in self.agents:
            raise KeyError(f"no GUI agent {name!r}")
        return self.agents[name]

    async def read(self, name: str, **kw) -> dict:
        return await self._get(name).read(**kw)

    async def desktop_tui_read(self, name: str) -> dict:
        return await self._get(name).desktop_tui_read()

    async def desktop_tui_navigate(self, name: str, action: str, view_id: str) -> dict:
        return await self._get(name).desktop_tui_navigate(action, view_id)

    async def desktop_tui_draft(self, name: str, draft: str, view_id: str) -> dict:
        return await self._get(name).desktop_tui_draft(draft, view_id)

    async def desktop_tui_submit(self, name: str, draft: str, review_id: str) -> dict:
        return await self._get(name).desktop_tui_submit(draft, review_id)

    async def send(self, name: str, text: str, paths: list[str], submit: bool) -> dict:
        return await self._get(name).send(text, paths, submit)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
