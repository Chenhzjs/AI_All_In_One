"""Discover candidates in already supplied text. Never open, import, execute or rewrite a file."""
from __future__ import annotations

import ast
import builtins
import io
import keyword
from pathlib import PurePosixPath
import re
import tokenize


# Explicit labels only. Ordinary prose, technical terms, public domains and
# references to imported packages are not evidence that a name is private.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_MAIL = re.compile(rf"(?<![a-z0-9_.%+-])[a-z0-9_.%+-]{{1,64}}@(?:{_LABEL}\.){{1,20}}"
                   r"[a-z]{2,63}(?![a-z0-9_-]|\.[a-z0-9])", re.I | re.ASCII)
_HOST = re.compile(rf"(?<![a-z0-9_.@-])(?:{_LABEL}\.){{1,20}}"
                   r"(?:internal|intranet|intra|corp|lan|localdomain|local)(?![a-z0-9_-]|\.[a-z0-9])",
                   re.I | re.ASCII)
_HOME = re.compile(r"(?<![a-zA-Z0-9._-])(?:/(?:Users|home)/|[a-zA-Z]:[\\/]{1,2}Users[\\/]{1,2})"
                   r"(?!Shared\b|Public\b|Default\b)\w(?:[\w.-]{0,62}[\w-])?(?![\w-]|\.\w)")
_CODE = re.compile(r"""(?:(?<![\w.])(?:project(?=[ \t]*:)|(?:internal[ _-])?code[ _-]?name)|代号|代號)"""
                   r"""["']?[ \t]*[:=：][ \t]*["'‘“\x60]?([^\W\d][\w-]{1,95})(?![\w-]|\.\w)""", re.I)


def privacy_candidates(text: str) -> dict[str, str]:
    """Return exact substrings. Keep a home prefix separate from the relative filename."""
    if not isinstance(text, str):
        return {}
    result = {}
    for pattern, kind in ((_MAIL, "email"), (_HOST, "host"), (_HOME, "home")):
        for match in pattern.finditer(text):
            result[match[0]] = kind
    for match in _CODE.finditer(text):
        if match[1] not in _RESERVED:
            result.setdefault(match[1], "codename")
    return result


_PYTHON = {".py", ".pyi", ".pyw"}
_SCRIPT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"}
_COMPILED = {".java", ".kt", ".kts", ".swift", ".go", ".rs", ".cs", ".c", ".h", ".cc", ".cpp", ".hpp"}
_RESERVED = set(keyword.kwlist) | set(vars(builtins)) | set("""
    as async await break case catch class const constructor continue default delete do else enum export extends
    false finally for from function get if implements import in instanceof interface let main new null of
    package private protected public return set static super switch this throw true try typeof undefined var
    void while with yield self cls args kwargs require module exports prototype final abstract
    boolean byte char double float long short string number bool unsigned signed auto mut object
""".split())


def _python_fragment(text):
    # Excerpts may start inside a class or end inside an expression. Only a
    # name at the start of a statement can be a simple assignment here.
    start = True
    pending = None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.NL):
                continue
            if pending in ("class", "def") and tok.type == tokenize.NAME:
                yield tok.string
            elif pending and tok.string == "=":
                yield pending
            pending = tok.string if start and tok.type == tokenize.NAME else None
            start = tok.type == tokenize.NEWLINE or tok.string in (";", "async")
    except (tokenize.TokenError, SyntaxError, ValueError, RecursionError):
        pass


def _python(text):
    # Avoid building deeply recursive syntax trees for untrusted generated
    # expressions. The token path also works for invalid or incomplete Python.
    if len(text) < 65536 and max(map(len, text.splitlines()), default=0) < 2048:
        try:
            module = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            pass
        else:
            for node in ast.walk(module):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    yield node.name
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    yield node.id
                elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                      and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                    yield node.attr
            return
    yield from _python_fragment(text)


# Skip strings, templates, comments and regex literals before matching
# declarations. Each string consumes its tail even when the excerpt ends early.
_LITERAL = re.compile(
    r'//[^\n]*|/\*.*?(?:\*/|\Z)|""".*?(?:"""|\Z)'
    r'|"(?:\\.|[^"\\\n])*+"?|\'(?:\\.|[^\'\\\n])*+\'?|\x60(?:\\.|[^\x60\\])*+\x60?'
    r'|(?<=[=(:,])[\t ]*/(?![*/])(?:\\.|[^/\\\n])*+/[a-z]*', re.S)
_IDENTIFIER = r"([^\W\d]\w*)(?![$\w])"
_DEFINITION = re.compile(r"(?<![\w.$])(?:(?:class|interface|enum|struct|trait|namespace|record|func|fn|fun|type)\s+"
                         r"|function(?:\s*\*\s*|\s+))" + _IDENTIFIER)
_BINDING = re.compile(r"(?<![\w.$])(?:const|let|var|val)\s+(?:mut\s+)?" + _IDENTIFIER)
_METHOD = re.compile(r"(?<![\w.$])" + _IDENTIFIER + r"\s*\([^(){};]*+\)\s*\{")
_RECEIVER = re.compile(r"\bfunc\s*\([^()]*\)\s*" + _IDENTIFIER)
_FIELD = re.compile(r"(?<![\w.$])(?:int|bool|byte|double|float|long|short|char|auto|String|boolean|final)"
                    r"\s+[*&]*" + _IDENTIFIER + r"\s*(?=[=;])")


def _other(text, suffix):
    source = _LITERAL.sub(" ", text)
    for pattern in (_DEFINITION, _BINDING, _METHOD):
        for match in pattern.finditer(source):
            yield match[1]
    if suffix == ".go":
        for match in _RECEIVER.finditer(source):
            yield match[1]
    if suffix in _COMPILED:
        for match in _FIELD.finditer(source):
            yield match[1]
    if suffix in _SCRIPT:
        # Additional bindings in a comma-separated statement. Commas in
        # function arguments, arrays and object values do not start a binding.
        for block in re.finditer(r"\b(?:const|var|let)\s+([^;\n]*+)", source):
            depth, expect = 0, False
            for token in re.findall(r"[$\w]+|[^\s]", block[1]):
                if expect:
                    yield token
                expect = token == "," and depth == 0
                if token in "([{":
                    depth += 1
                elif token in ")]}":
                    depth = max(0, depth - 1)


def declared_names(path: str, content: str) -> set[str]:
    """Collect likely declarations, including identifiers derived from aliases.

    These are candidates for collision checks, not a list of terms to redact.
    """
    if not isinstance(path, str) or not isinstance(content, str) or not content:
        return set()
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _PYTHON:
        names = _python(content.removeprefix("\ufeff"))
    elif suffix in _SCRIPT or suffix in _COMPILED:
        names = _other(content, suffix)
    else:
        return set()
    return {name for name in names if 1 < len(name) <= 240 and (len(name) > 2 or not name.isascii())
            and name.isidentifier() and name not in _RESERVED and not name.startswith("__")}
