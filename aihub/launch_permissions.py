"""Local CLI permission preferences, separate from shared projects and task messages."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile

from . import codex_permissions


@dataclass(frozen=True)
class Mode:
    label: str
    hint: str
    flags: tuple[str, ...]
    approval: str = ""


_CLI = Mode("CLI default", "Use the permissions configured in the CLI.", ())
_AUTO = "Automatically approve tool requests. System and organization restrictions still apply."
MODES = {
    "codex": {
        "": _CLI,
        "ask": Mode("Ask for approval", "You review requests outside the workspace.", codex_permissions.FLAGS["ask"]),
        "auto": Mode("Approve for me", "Codex reviews requests for more access.", codex_permissions.FLAGS["auto"]),
        "never": Mode("Never ask", "Requests for more access are denied.", codex_permissions.FLAGS["never"]),
        "full": Mode("Full Access", "No sandbox or command approvals.", codex_permissions.FLAGS["full"]),
    },
    "agy": {
        "": _CLI,
        "auto": Mode("Auto", "Use Gemini’s auto execution mode.", ("--mode", "auto")),
        "edits": Mode("Accept edits", "Let Gemini accept file edits.", ("--mode", "accept-edits")),
        "plan": Mode("Plan", "Start Gemini in planning mode.", ("--mode", "plan")),
        "full": Mode("Auto-approve tools", _AUTO, ("--dangerously-skip-permissions",), "auto-approve"),
    },
    "claude": {
        "": _CLI,
        "ask": Mode("Manual", "Review Claude’s permission requests.", ("--permission-mode", "manual"), "user"),
        "auto": Mode("Auto", "Claude reviews tool requests.", ("--permission-mode", "auto"), "auto-review"),
        "edits": Mode("Accept edits", "Approve file edits automatically.", ("--permission-mode", "acceptEdits")),
        "plan": Mode("Plan", "Start Claude in planning mode.", ("--permission-mode", "plan")),
        "never": Mode("Don’t ask", "Deny requests that would need approval.", ("--permission-mode", "dontAsk"), "deny"),
        "full": Mode("Bypass permissions", _AUTO, ("--permission-mode", "bypassPermissions"), "auto-approve"),
    },
}


class StartPermissions:
    """Shared by the Mac hub and its in-process node, outside the writable project tree."""

    def __init__(self, data: Path, agent: str):
        self.agent = agent
        self.modes = MODES[agent]
        self.path = data / (agent + "-permissions")
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            self.value = ""  # installations without an explicit choice follow the CLI
            return
        if (self.path.is_symlink() or not self.path.is_file() or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 32):
            raise ValueError("Invalid private launch permissions file.")
        self.value = self.validate(self.path.read_text(encoding="utf-8").strip())

    def save(self, value: str) -> None:
        value = self.validate(value)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
            stream.write((value + "\n").encode())
        os.replace(stream.name, self.path)
        self.value = value

    def validate(self, value: object) -> str:
        if not isinstance(value, str) or value not in self.modes:
            raise ValueError("Choose a supported permission mode for this agent.")
        return value

    def selected(self, override: str | None = None) -> Mode:
        return self.modes[self.value if override is None else self.validate(override)]

    def describe(self, override: str | None = None) -> dict:
        if self.agent == "codex":
            return codex_permissions.describe(self.value if override is None else self.validate(override))
        choice = self.selected(override)
        result = {"mode": choice.label}
        if choice.approval:
            result["approval"] = choice.approval
        return result

    def options(self) -> dict:
        return {"default": self.value, "modes": [
            {"id": key, "label": mode.label, "hint": mode.hint, "warn": key == "full"}
            for key, mode in self.modes.items()]}
