"""Recognize *visible* native side conversations. Never infer an answer from a chat log."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Card:
    answer: str = ""
    controls: tuple[str, ...] = ()
    question: str = ""
    branch: str = ""
    tab_action: str = ""


_CODEX = re.compile(r"\bSide \d+/\d+ from \S+", re.I)
_HINT = re.compile(r"(?:enter/esc to dismiss|esc to close|\(enter/esc to cancel\))", re.I)
_LINE = re.compile(r"[─━╭╮╰╯└┘┌┐ ]{3,}")


def _clean(line):
    return re.sub(r"[\u2066-\u206f]", "", line).strip().strip("│┃┆╎▎▏").strip()


def visible(agent: str, screen: str, *, colors: str | None = None) -> Card | None:
    lines = screen.rstrip().splitlines()
    if not lines:
        return None
    if agent == "codex":
        footer = lines[-1].strip()
        marker = _CODEX.search(footer)
        if not marker or "?" not in footer and "to cycle" not in footer:
            return None
        branch = marker.group()
        controls = ("C-c",) if re.search(r"(?:⌃|ctrl\+)c to stop & leave", footer, re.I) else ()
        prompts = [i for i, s in enumerate(lines) if re.match(r"^\s*[›»](?:\s|$)", s)]
        if len(prompts) < 2:
            return Card(controls=controls, branch=branch)
        first, last = prompts[-2:]
        block = lines[first+1:last]
        # A side turn starts at its own prompt. Never label inherited or earlier
        # output as the response when the current prompt has scrolled offscreen.
        start = next((i for i, s in enumerate(block) if s.lstrip().startswith("• ")), None)
        question = lines[first].strip()[1:].strip()
        if start is None or re.match(r"• Working \(", block[start].strip()):
            return Card("", controls, question, branch)
        while block and (not block[-1].strip() or _LINE.fullmatch(block[-1].strip())
                         or re.fullmatch(r"Worked for .+ • \d{1,2}:\d{2}.*", block[-1].strip())):
            block.pop()
        answer = "\n".join(block[start:]).strip().removeprefix("• ")
        return Card(answer, controls, question, branch)
    if agent not in ("agy", "claude"):
        return None
    # Both clients put a dismiss hint on a temporary card. Plain mentions of
    # /btw in a draft, answer, slash menu or past messages are not controls.
    rows = [_clean(s) for s in lines]
    end = next((i for i in range(len(rows)-1, max(-1, len(rows)-18), -1) if _HINT.search(rows[i])), None)
    if end is None:
        return None
    hint = rows[end]
    if any(re.search(r"\b(?:approve|enter to (?:select|confirm|submit)|allow once)\b", s, re.I)
           for s in rows[end:]):
        return None
    if agent == "claude":
        if end != len(rows) - 1 or not hint.lower().endswith("esc to close"):
            return None
        start = next((i for i in reversed(range(end)) if lines[i].startswith("  /btw ")), None)
        if start is None:
            return None
        # Claude keeps headings in chronological order even while browsing.
        # Only the selected /btw is bold. Colors have already been checked
        # against the exact plain frame and never become response text.
        question = rows[start][5:].strip()
        if "to browse" in hint:
            question = question if "f to fork" in hint else ""
            if colors:
                decorated = colors.splitlines()
                for i in range(start, -1, -1):
                    if not lines[i].startswith("  /btw "):
                        break
                    if i < len(decorated) and "\x1b[1m" in decorated[i].partition("/btw ")[0]:
                        question = rows[i][5:].strip()
                        break
        body = "\n".join(s.removeprefix("    ").rstrip() for s in lines[start+1:end]).strip("\n")
        if re.fullmatch(r".?\s*Answering(?:…|\.\.\.)", body.strip()):
            body = ""
        controls = ("Escape", "S-Left", "S-Right") if "⇧←/→ to browse" in hint else ("Escape",)
        return Card(body, controls, question)
    # Gemini renders the side card above the ordinary composer. Its /help
    # viewer shares the same dismiss hint, so require a visible /btw heading.
    if "enter/esc" not in hint.lower():
        return None
    heading = next(((i, title) for i in reversed(range(end))
                    if (title := rows[i].lstrip("╭─●✳✻ ")).startswith(("/btw ", "/help "))), None)
    if not heading or not heading[1].startswith("/btw "):
        return None
    start, title = heading
    controls = ("Escape",)
    # Only the card footer can identify the direction of the Tab toggle.
    # A mention in the answer or the main composer is not a card action.
    tab = re.search(r"(?<![\w+])tab to (expand|collapse)\b", hint, re.I)
    if tab:
        controls += ("Tab",)
    if "↑/↓ to scroll" in hint.lower():
        controls += ("Up", "Down")
    if "←/→ to navigate" in hint.lower():
        controls += ("Left", "Right")
    return Card("\n".join(rows[start+1:end]).strip(), controls, title[5:].strip(),
                tab_action=tab[1].lower() if tab else "")
