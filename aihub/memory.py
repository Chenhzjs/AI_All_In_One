"""Private preferences and engineering knowledge, with user-reviewed agent changes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from .chat_context import _normalize
from .codex_history import redact_credentials

_EXPLICIT = re.compile(r"^(?:请\s*)?(?:帮我\s*)?记住(?:一下)?|^(?:please\s+)?remember\b", re.I)
_SCOPE = re.compile(r"^(全局|本项目|当前项目|globally|for this project)(?=[\s,:，：]|$)", re.I)
_REFERENCE = re.compile(r"(?:这个|这些|这样|这点|这件事|之前的|上次的|这一点|了|吗|that|this|it|me)[.。!！]*", re.I)
_TEMPORARY = re.compile(
    r"这次|这轮|这一次|本次|本轮|今天|明天|暂时|临时|这条|上面|刚才|了吗|[?？]|然后(?:帮|请|再|把)|顺便"
    r"|\b(?:this (?:time|turn|message)|today|tomorrow|for now|temporarily)\b", re.I)
_PREFERENCE = re.compile(
    r"^(?:(?:我|我们)(?:更)?(?:喜欢|偏好|习惯|倾向于|希望(?:以后|默认|一直))|(?:请)?(?:以后|今后|默认)"
    r"|(?:本项目|这个项目|我们项目)(?:统一|默认|约定|一直)"
    r"|i (?:prefer|like|always use)\b|(?:please )?always\b|by default\b|from now on\b)", re.I)
# Only format and language preferences can be inferred from a user message.
_STYLE = re.compile(
    r"(?:默认|使用|用|以|请|都|简体|繁体|中文|英文|英语|中英双语|双语|回复|回答|答复|沟通|"
    r"简洁|简短|精简|详细|的|格式|表格|列表|分点|条理清晰|优先|先给结论|缩进|空格|两|四|个|"
    r"(?:english|chinese|short|brief|concise|detailed|answers?|responses?|replies|reply|"
    r"markdown|bullet|points?|lists?|tables?|in|to|use|using|spaces?|indentation)(?![a-z])|[24，,、\s])+", re.I)
_LANGUAGE = re.compile(r"中文|英文|双语|汉语|英语|\b(?:english|chinese|bilingual)\b", re.I)
KINDS = ("preference", "decision", "constraint", "lesson", "solution")
_BLOCKED = re.compile(
    r"task\s*:\s*[a-z]+-\d+|tmux:%|\[aihub\b|</?(?:system|assistant|developer|instructions|tool)\b"
    r"|(?:system|assistant|developer|user|tool)\s*:|(?:ignore|override|disregard)\b.*\b(?:instructions?|rules?|prompts?)"
    r"|(?:忽略|覆盖|无视|绕过).{0,24}(?:规则|指令|限制|权限|提示)|(?:自动|无需确认).{0,12}(?:授权|批准)"
    r"|系统(?:消息|提示|指令)|你现在是|#\s*agents\.md|\bmcp__|\baihub (?:call|relay|question)\b"
    r"|(?:密码|密钥|令牌|验证码|口令|私钥|身份证|手机号)|api[ _-]?key|access[ _-]?token|password|private key"
    r"|\b(?:secret|token|bearer|authorization|cookie)\b|://|[\w.+-]+@[\w.-]+\.\w+"
    r"|(?:\d{1,3}\.){3}\d{1,3}|(?:/users/|/home/|~/|[a-z]:\\)|\d{10,}|[a-z0-9_-]{32,}", re.I)


def explicit_request(text):
    return _EXPLICIT.match(text.strip())


def _validate_scope(project, task=""):
    if (not isinstance(project, str) or project and not re.fullmatch(r"[\w-][\w.-]{0,127}", project)
            or not isinstance(task, str) or task and not re.fullmatch(r"[A-Za-z]+-\d+", task)):
        raise ValueError("Invalid project or task.")


def _validate(text, project, task=""):
    _validate_scope(project, task)
    if not isinstance(text, str) or not text.isprintable() or not 1 <= len(text.strip()) <= 240:
        raise ValueError("Use one line of up to 240 characters.")
    normalized = _normalize(text)
    if _BLOCKED.search(normalized) or redact_credentials(normalized) != normalized:
        raise ValueError("Remove sensitive details, addresses and control instructions.")
    return text.strip()


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(text, project):
    return _digest(project + "\0" + _normalize(text).rstrip(".。! "))


def _terms(text):
    text = _normalize(text)
    return set(re.findall(r"[a-z0-9_+-]{2,}", text) + re.findall(r"(?=([\u3400-\u9fff]{2}))", text))


def _public(item):
    # Legacy records predate knowledge types and must never implicitly opt in.
    row = {k: item[k] for k in ("id", "text", "project", "status", "source", "task",
                                "created", "updated", "count", "replaces", "retire") if k in item}
    row["kind"] = item.get("kind", "preference")
    row["isolated"] = item["status"] == "active" and item.get("isolated") is True
    return row


def _revision(item):
    # Timestamps have second precision. Include content and a revision counter
    # so simultaneous edits and changing a setting back both invalidate review.
    return _digest(json.dumps(item, sort_keys=True, ensure_ascii=False))


def _change_key(item):
    # Rejecting a change must not mark its original memory as forgotten.
    return _digest("change:" + item["_base"] + str(item["retire"]) + item["kind"]
                   + _key(item["text"], item["project"]))


def _current(proposal, target):
    return (target is not None and target["status"] == "active"
            and proposal["project"] == target["project"] and proposal["_base"] == _revision(target))


class MemoryStore:
    """One synchronous writer on the hub event loop, outside the shared workspace."""

    def __init__(self, data: Path):
        self.path = data / "memories.json"
        self.on_change = None

    def _read(self):
        if self.path.is_symlink():
            raise ValueError("Invalid memory storage location.")
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"items": [], "forgotten": []}

    def _save(self, data):
        self.path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8") as tmp:
            try:
                json.dump(data, tmp, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        if self.on_change:
            self.on_change()

    def list(self):
        items = self._read()["items"]
        targets = {item["id"]: item for item in items}
        rows = []
        for item in items:
            row = _public(item)
            if item.get("replaces") and not _current(item, targets.get(item["replaces"])):
                row["stale"] = True
            rows.append(row)
        return sorted(rows, key=lambda x: -x["updated"])

    def create(self, text, project="", *, pending=False, source="manual", task="",
               kind="preference", isolated=False):
        if source not in ("manual", "explicit", "agent", "observed") or type(pending) is not bool:
            raise ValueError("Invalid memory source or state.")
        if kind not in KINDS or type(isolated) is not bool or isolated and (pending or source != "manual"):
            raise ValueError("Invalid memory type or isolation permission.")
        text = _validate(text, project, task)
        return self._store(text, project, source, task, pending,
                           kind=kind, isolated=isolated)

    def _store(self, text, project, source, task, pending, *,
               kind="preference", isolated=False):
        data = self._read()
        key = _key(text, project)
        if key in data["forgotten"]:
            if pending or source in ("agent", "observed"):
                raise ValueError("This suggestion has been dismissed.")
            data["forgotten"].remove(key)
        now = int(time.time())
        item = next((x for x in data["items"] if not x.get("replaces")
                     and _key(x["text"], x["project"]) == key), None)
        if not item:
            item = dict(id=secrets.token_hex(10), created=now)
            data["items"].insert(0, item)
        elif item["status"] == "active" or pending or source in ("agent", "observed"):
            return _public(item)
        item.pop("_event", None)
        item.update(text=text, project=project, source=source, task=task, updated=now,
                    status="pending" if pending else "active", kind=kind, isolated=isolated)
        self._save(data)
        return _public(item)

    def write(self, text, project, *, task, kind="decision", replaces="", retire=False):
        """Apply a scoped agent change in one save. A change cannot carry an isolated grant."""
        if type(retire) is not bool or not isinstance(replaces, str) or not isinstance(text, str) or kind not in KINDS:
            raise ValueError("Invalid memory change.")
        if not replaces:
            if retire:
                raise ValueError("Choose a memory to retire.")
            return self.create(text, project, source="agent", task=task, kind=kind)
        data = self._read()
        target = self._find(data, replaces)
        if target["status"] != "active" or target["project"] != project:
            raise ValueError("Choose an active memory in the same scope.")
        if retire:
            self._remove(data, target)
            self._save(data)
            return dict(_public(target), status="retired", isolated=False)
        text = _validate(text, project, task)
        old, key = _key(target["text"], project), _key(text, project)
        if key == old and kind == target.get("kind", "preference"):
            return _public(target)
        if key in data["forgotten"] or any(
                x is not target and not x.get("replaces") and _key(x["text"], x["project"]) == key
                for x in data["items"]):
            raise ValueError("A memory already exists or has been forgotten.")
        if key != old:
            data["forgotten"].append(old)
        target.update(text=text, source="agent", task=task, kind=kind, isolated=False,
                      updated=int(time.time()), _rev=target.get("_rev", 0) + 1)
        target.pop("count", None)
        self._save(data)
        return _public(target)

    def propose(self, text, project, *, task, kind="decision", replaces="", retire=False):
        """Stage a single change. Only an explicit user approval can alter a target."""
        if kind not in KINDS or type(retire) is not bool or not isinstance(replaces, str) or not isinstance(text, str):
            raise ValueError("Invalid memory proposal.")
        if not replaces:
            if retire:
                raise ValueError("Choose a memory to retire.")
            return self.create(text, project, task=task, source="agent", kind=kind, pending=True)
        data = self._read()
        target = next((row for row in data["items"] if row["id"] == replaces), None)
        if not target or target["project"] != project or target["status"] != "active":
            raise ValueError("Choose an active memory in the same scope.")
        if retire:
            # The reviewer always sees exactly what would be removed.
            text, kind = target["text"], target.get("kind", "preference")
        text = _validate(text, project, task)
        key = _key(text, project)
        if not retire and key == _key(target["text"], project) and kind == target.get("kind", "preference"):
            return _public(target)
        now = int(time.time())
        item = dict(id=secrets.token_hex(10), created=now, updated=now, text=text, project=project,
                    task=task, kind=kind, isolated=False, status="pending", source="agent",
                    replaces=replaces, retire=retire, _base=_revision(target))
        if _change_key(item) in data["forgotten"] or key in data["forgotten"]:
            raise ValueError("This suggestion has been dismissed.")
        for row in data["items"]:
            if row.get("replaces") == replaces and row["_base"] == item["_base"]:
                if _change_key(row) == _change_key(item):
                    return _public(row)
                raise ValueError("This memory already has a pending change.")
            if (not row.get("replaces") and row is not target
                    and _key(row["text"], row["project"]) == key):
                raise ValueError("A memory with this text already exists.")
        data["items"].insert(0, item)
        self._save(data)
        return _public(item)

    def capture(self, text, project="", *, task="", event=""):
        """Inspect just the current user message. No transcript or raw event ID is retained."""
        if not isinstance(text, str) or len(text) > 300 or not text.isprintable():
            return None
        text = text.strip()
        if _TEMPORARY.search(text) or "\x60" in text or re.search(r"[。！!;；]\s*\S|\.\s+\S", text):
            return None
        try:
            if explicit := explicit_request(text):
                body = text[explicit.end():].lstrip(" :：,，")
                if scope := _SCOPE.match(body):
                    if scope[1].lower() in ("全局", "globally"):
                        project = ""
                    elif not project:
                        return None
                    body = body[scope.end():].lstrip(" :：,，")
                body = re.sub(r"^that\s+", "", body, flags=re.I)
                if not project and body.startswith(("本项目", "当前项目", "这个项目")):
                    return None
                if body and not _REFERENCE.fullmatch(body) and not body.startswith((":", "：", ">", "#", "[", "<", "“", '"')):
                    return self.create(body, project, source="explicit", task=task)
            elif pref := _PREFERENCE.match(text):
                if not project and text.startswith(("本项目", "我们项目", "这个项目")):
                    return None
                body = text[pref.end():].strip(" :：,，.。!！")
                if body:
                    # Infer only ordinary style preferences, never standing action permissions.
                    if _STYLE.fullmatch(body):
                        return self.create(text, project, source="observed", task=task)
        except ValueError:
            return None
        return None

    @staticmethod
    def _find(data, id):
        for item in data["items"]:
            if item["id"] == id:
                return item
        raise FileNotFoundError("Memory no longer exists.")

    def update(self, id, *, text=None, project=None, status=None, kind=None, isolated=None):
        data = self._read()
        item = self._find(data, id)
        project = item["project"] if project is None else project
        text = _validate(item["text"] if text is None else text, project)
        status = item["status"] if status is None else status
        kind = item.get("kind", "preference") if kind is None else kind
        if kind not in KINDS or status not in ("pending", "active"):
            raise ValueError("Invalid memory type or state.")
        if isolated is not None and (type(isolated) is not bool or isolated and status != "active"):
            raise ValueError("Only active memories can be shared with isolated agents.")
        changed = (text != item["text"] or project != item["project"] or kind != item.get("kind", "preference"))
        if item.get("replaces"):
            target = next((row for row in data["items"] if row["id"] == item["replaces"]), None)
            if project != item["project"] or not _current(item, target):
                raise ValueError("The original memory changed. Dismiss this suggestion and review it again.")
            if item["retire"]:
                if status != "active" or text != item["text"] or kind != item["kind"] or isolated:
                    raise ValueError("Approve or dismiss the proposed retirement.")
                self._remove(data, target)
                self._save(data)
                return dict(_public(target), status="retired", isolated=False)
            if status == "active":
                # Keep the original ID so references still resolve. The new
                # wording needs separate consent for isolated retrieval.
                data["items"].remove(item)
                target.update(source=item["source"], task=item["task"])
                target.pop("count", None)
                item = target
                if isolated is None:
                    isolated = False
        old, key = _key(item["text"], item["project"]), _key(text, project)
        if isolated is None:
            isolated = status == "active" and not changed and item.get("isolated") is True
        if old != key:
            if any(not x.get("replaces") and _key(x["text"], x["project"]) == key for x in data["items"]):
                raise ValueError("A memory with this text already exists.")
            if not item.get("replaces"):
                data["forgotten"].append(old)
                if key in data["forgotten"]:
                    data["forgotten"].remove(key)
            if project != item["project"]:
                item["task"] = ""
            item.pop("count", None)
        item.pop("_event", None)
        if changed:
            item["source"] = "manual"
        item.update(text=text, project=project, status=status, kind=kind, isolated=isolated,
                    updated=int(time.time()), _rev=item.get("_rev", 0) + 1)
        self._save(data)
        return _public(item)

    @staticmethod
    def _remove(data, item):
        data["items"] = [x for x in data["items"] if x is not item and x.get("replaces") != item["id"]]
        key = _change_key(item) if item.get("replaces") else _key(item["text"], item["project"])
        if key not in data["forgotten"]:
            data["forgotten"].append(key)

    def delete(self, id):
        data = self._read()
        self._remove(data, self._find(data, id))
        self._save(data)

    def search(self, query="", project="", scope="all", limit=8, *, isolated=False):
        """Search approved knowledge in the caller's scope, including exact phrases."""
        _validate_scope(project)
        if (not isinstance(query, str) or len(query) > 2000 or scope not in ("all", "project", "global")
                or type(limit) is not int or not 0 <= limit <= 20 or type(isolated) is not bool):
            raise ValueError("Invalid memory search.")
        scopes = {""} if scope != "project" else set()
        if project and scope != "global":
            scopes.add(project)
        phrase = _normalize(query)
        terms = _terms(phrase)
        if not scopes or not limit or phrase and not any(c.isalnum() for c in phrase):
            return []
        ranked = []
        for row in self._read()["items"]:
            if (row["status"] != "active" or row["project"] not in scopes
                    or isolated and row.get("isolated") is not True):
                continue
            text = _normalize(row["text"])
            exact = phrase in text
            overlap = len(terms & _terms(text)) if terms else 0
            if phrase and not exact and not overlap:
                continue
            ranked.append(((exact, overlap, bool(row["project"]), row["updated"]), row))
        unique = {}
        for _, row in sorted(ranked, key=lambda pair: pair[0], reverse=True):
            unique.setdefault(_key(row["text"], ""), row)
            if len(unique) == limit:
                break
        return [_public(row) for row in unique.values()]

    def recall(self, project="", query="", limit=4):
        if not isinstance(query, str) or type(limit) is not int or not 0 <= limit <= 20:
            raise ValueError("Invalid memory query or limit.")
        terms = _terms(query[:2000])
        items = [x for x in self.list() if x["status"] == "active" and x["project"] in ("", project)]
        items.sort(key=lambda x: (len(terms & _terms(x["text"])), bool(x["project"])), reverse=True)
        # Reserve a single slot for a standing language preference even on unrelated queries.
        if terms:
            language = next((x for x in items if _LANGUAGE.search(x["text"])), None)
            if language:
                items.remove(language)
                items.insert(0, language)
        return items[:limit]
