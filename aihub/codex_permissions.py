"""Launch policies for local Codex terminals. Never accept arbitrary CLI flags."""
from __future__ import annotations

FLAGS = {
    "": (),
    "ask": ("--sandbox", "workspace-write", "--ask-for-approval", "on-request", "-c", "approvals_reviewer=user"),
    "auto": ("--approve-for-me",),
    "never": ("--sandbox", "workspace-write", "--ask-for-approval", "never"),
    "full": ("--sandbox", "danger-full-access", "--ask-for-approval", "never"),
}


def describe(mode: str) -> dict:
    """Report the launch request, not a promise about later changes or host restrictions."""
    if not mode:
        return {"mode": "CLI default"}
    label = {"ask": "Ask for approval", "auto": "Approve for me", "never": "Never ask", "full": "Full Access"}
    return {"mode": label[mode], "sandbox": "danger-full-access" if mode == "full" else "workspace-write",
            "approval": {"ask": "user", "auto": "auto-review", "never": "never", "full": "never"}[mode]}
