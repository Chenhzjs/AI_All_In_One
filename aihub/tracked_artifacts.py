"""User-selected workspace files and their optional, private, bounded version cache."""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time
import unicodedata

from .artifacts import _folder, _safe


_MIB = 1024 * 1024
_POLICIES = {"auto": (5 * _MIB, 3), "history": (50 * _MIB, 5), "latest": (0, 0)}
LIMIT_BYTES = 256 * _MIB
MAX_PRODUCTS = 300
_FULL = "Version storage is full. Tracking the source file without a new copy."
_PRIVATE = re.compile(
    r"(^|[._ -])(id_(rsa|dsa|ecdsa|ed25519)|service[._ -]?account|keychain|netrc|"
    r"pem|p12|pfx|kdbx?|jks|der|cer|crt|keystore|keyring|access[._ -]?token)([._ -]|$)"
)
_RESERVED = re.compile(r"(?:agents|claude|gemini|t-\d+)\.md|mcp\.json|node\.toml|hub\.toml")
_INVALID = "Choose a regular, non-private file in a project or the shared artifacts folder."


def validate_rel(rel: str) -> str:
    """Explicit tracking allows build outputs and any format, including extensionless files."""
    if not isinstance(rel, str) or not rel.isprintable() or len(rel) > 1024:
        raise ValueError(_INVALID)
    parts = rel.split("/")
    if (not (parts[0] == "projects" and len(parts) >= 3 or parts[0] == "artifacts" and len(parts) >= 2)
            or len(parts) > 64 or _RESERVED.fullmatch(parts[-1].casefold())):
        raise ValueError(_INVALID)
    for part in parts:
        name = part.casefold()
        if (part != part.strip() or part.endswith(".") or _PRIVATE.search(name)
                or re.search(r"%[a-f0-9]{2}", name)
                or not _safe(part) and name not in {"build", "dist", "target"}):
            raise ValueError(_INVALID)
    return rel


def _project(rel):
    return rel.split("/", 2)[1] if rel.startswith("projects/") else ""


def _key(rel):
    return unicodedata.normalize("NFC", rel.casefold())


def _stamp(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(_INVALID)
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def _source(root, rel, previous, limit):
    """Pin the entire directory chain. Skip hashing unchanged files on periodic refresh."""
    *parts, name = validate_rel(rel).split("/")
    with ExitStack() as stack:
        folder = stack.enter_context(_folder(None, root))
        for part in parts:
            folder = stack.enter_context(_folder(folder, part))
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        stamp = _stamp(info)
        if previous == stamp:
            return None
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as stream:
            if _stamp(os.fstat(fd)) != stamp:
                raise ValueError(_INVALID)
            # Large files are hashed incrementally, never buffered or copied.
            digest = hashlib.sha256()
            content = bytearray() if limit and info.st_size <= limit else None
            remaining = info.st_size
            while remaining:
                block = stream.read(min(remaining, _MIB))
                if not block:
                    raise ValueError("File changed during capture. Try again.")
                remaining -= len(block)
                digest.update(block)
                if content is not None:
                    content.extend(block)
            if (_stamp(os.fstat(fd)) != stamp
                    or _stamp(os.stat(name, dir_fd=folder, follow_symlinks=False)) != stamp):
                raise ValueError("File changed during capture. Try again.")
        return stamp, info.st_size, info.st_mtime, digest.hexdigest(), content


_SCHEMA = """
PRAGMA auto_vacuum = FULL;
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS products(
    id TEXT PRIMARY KEY, path_key TEXT UNIQUE, rel TEXT, title TEXT, task TEXT, policy TEXT,
    revision INTEGER, stamp TEXT, size INTEGER, mtime REAL, digest TEXT, missing INTEGER,
    notice TEXT, updated INTEGER
);
CREATE TABLE IF NOT EXISTS copies(digest TEXT PRIMARY KEY, content BLOB);
CREATE TABLE IF NOT EXISTS versions(
    product TEXT REFERENCES products(id) ON DELETE CASCADE, revision INTEGER, name TEXT,
    size INTEGER, mtime REAL, digest TEXT REFERENCES copies(digest),
    PRIMARY KEY(product, revision)
);
CREATE INDEX IF NOT EXISTS version_digest ON versions(digest);
PRAGMA user_version = 1;
COMMIT;
"""


def _collect(db):
    db.execute("DELETE FROM copies WHERE NOT EXISTS (SELECT 1 FROM versions WHERE versions.digest=copies.digest)")


def _stored_bytes(db):
    return db.execute("SELECT COALESCE(sum(length(content)),0) FROM copies").fetchone()[0]


def _fits(db, digest, size):
    if db.execute("SELECT 1 FROM copies WHERE digest=?", (digest,)).fetchone():
        return True
    return _stored_bytes(db) + size <= LIMIT_BYTES


def _snapshot(db, row, content):
    """Keep the prior history if the current file is too big or the shared budget is full."""
    limit, count = _POLICIES[row["policy"]]
    product = row["id"]
    if content is None and count:
        return f"Over the {limit // _MIB} MiB limit. Tracking the source file without a new copy."
    if not count:
        db.execute("DELETE FROM versions WHERE product=?", (product,))
        _collect(db)
        return ""
    db.execute("SAVEPOINT cache")
    # Prune in the same transaction so replacing an old copy can free budget for a new one.
    db.execute("""DELETE FROM versions WHERE product=? AND revision < ? AND revision NOT IN
               (SELECT revision FROM versions WHERE product=? AND revision < ? ORDER BY revision DESC LIMIT ?)""",
               (product, row["revision"], product, row["revision"], count - 1))
    _collect(db)
    digest = row["digest"]
    if not _fits(db, digest, len(content)):
        db.execute("ROLLBACK TO cache")
        db.execute("RELEASE cache")
        return _FULL
    if not db.execute("SELECT 1 FROM copies WHERE digest=?", (digest,)).fetchone():
        db.execute("INSERT INTO copies VALUES(?,?)", (digest, content))
    db.execute("INSERT OR REPLACE INTO versions VALUES(?,?,?,?,?,?)",
               (product, row["revision"], Path(row["rel"]).name, row["size"], row["mtime"], digest))
    db.execute("RELEASE cache")
    return ""


def _public(db, row):
    history = [dict(item) for item in db.execute(
        "SELECT revision,name,size,mtime FROM versions WHERE product=? ORDER BY revision DESC", (row["id"],))]
    used = db.execute("""SELECT COALESCE(sum(length(content)),0) FROM copies
                       WHERE digest IN (SELECT digest FROM versions WHERE product=?)""", (row["id"],)).fetchone()[0]
    return dict(id=row["id"], rel=row["rel"], name=Path(row["rel"]).name,
                project=_project(row["rel"]), task=row["task"], title=row["title"], policy=row["policy"],
                revision=row["revision"], size=row["size"], mtime=row["mtime"], missing=bool(row["missing"]),
                versions=history, stored_bytes=used, notice=row["notice"])


class TrackedArtifacts:
    """All methods are synchronous. Call from a worker thread, including periodic refresh."""

    def __init__(self, root: Path, data: Path):
        self.root = Path(root)
        self.path = Path(data) / "tracked-artifacts.sqlite3"

    @contextmanager
    def _db(self, *, write=False):
        if os.name != "posix" or self.path.parent.is_symlink():
            raise OSError("Artifact storage requires a private local directory.")
        if write:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise OSError("Unsafe artifact storage.")
        try:
            uri = self.path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
            with closing(sqlite3.connect(uri, uri=True, timeout=20)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                if write and not db.execute("PRAGMA user_version").fetchone()[0]:
                    db.executescript(_SCHEMA)
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
        except sqlite3.Error as exc:
            raise OSError("Could not access artifact storage. Check local disk space.") from exc

    def overview(self) -> dict:
        """The same content may back several products. Count it once for the shared limit."""
        result = dict(items=[], stored_bytes=0, limit_bytes=LIMIT_BYTES)
        if not self.path.exists():
            return result
        with self._db() as db:
            # A concurrent first writer may not have committed the schema yet.
            if db.execute("PRAGMA user_version").fetchone()[0]:
                rows = db.execute("SELECT * FROM products ORDER BY updated DESC")
                result.update(items=[_public(db, row) for row in rows], stored_bytes=_stored_bytes(db))
        return result

    def list(self) -> list[dict]:
        return self.overview()["items"]

    def _capture(self, db, row, *, force=False):
        retry = row["notice"] == _FULL and _fits(db, row["digest"], row["size"])
        previous = None if force or row["missing"] or retry else row["stamp"]
        try:
            found = _source(self.root, row["rel"], previous, _POLICIES[row["policy"]][0])
        except OSError:
            raise ValueError(_INVALID) from None
        if found is None:
            return False
        stamp, size, mtime, digest, content = found
        revision = row["revision"] + (row["digest"] != digest)
        row.update(stamp=stamp, size=size, mtime=mtime, digest=digest, revision=revision)
        notice = _snapshot(db, row, content)
        row.update(notice=notice, missing=0, updated=time.time_ns())
        db.execute("""UPDATE products SET path_key=:path_key,rel=:rel,title=:title,task=:task,policy=:policy,
                    revision=:revision,stamp=:stamp,size=:size,mtime=:mtime,digest=:digest,missing=:missing,
                    notice=:notice,updated=:updated WHERE id=:id""", row)
        return True

    def track(self, rel, *, title="", policy=None, task="", product_id="", create_only=False) -> dict:
        rel = validate_rel(rel)
        if (not isinstance(title, str) or len(title) > 120 or not title.isprintable()
                or not isinstance(task, str) or task and not re.fullmatch(r"[A-Za-z]{1,16}-\d{1,16}", task)
                or not isinstance(product_id, str) or product_id and not re.fullmatch("[a-f0-9]{32}", product_id)
                or policy is not None and (not isinstance(policy, str) or policy not in _POLICIES)
                or type(create_only) is not bool or create_only and product_id):
            raise ValueError("Check the product title, retention policy and file details.")
        with self._db(write=True) as db:
            found = db.execute("SELECT * FROM products WHERE path_key=?", (_key(rel),)).fetchone()
            if found and _project(rel) != _project(found["rel"]):
                raise ValueError("Choose a file in the same project.")
            if product_id:
                if found and found["id"] != product_id:
                    raise ValueError("Another product already tracks this file.")
                found = db.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
                if not found or _project(rel) != _project(found["rel"]):
                    raise ValueError("Choose an existing product and a file in the same project.")
            if not found:
                if db.execute("SELECT count(*) FROM products").fetchone()[0] >= MAX_PRODUCTS:
                    raise ValueError("Stop tracking another product before adding a new one.")
                row = dict(id=secrets.token_hex(16), title="", task="", policy="auto", revision=0,
                           digest="", stamp="", missing=0, notice="")
                db.execute("INSERT INTO products(id) VALUES(?)", (row["id"],))
            else:
                row = dict(found)
            if not (found and create_only):
                row.update(rel=rel, path_key=_key(rel), title=title.strip() or row["title"] or Path(rel).name[:120],
                           policy=policy or row["policy"], task=task or row["task"])
            force = not found or row["policy"] != found["policy"] or row["rel"] != found["rel"]
            if not self._capture(db, row, force=force) and row != dict(found):
                db.execute("UPDATE products SET title=?,task=?,updated=? WHERE id=?",
                           (row["title"], row["task"], time.time_ns(), row["id"]))
            return _public(db, row)

    def refresh(self) -> bool:
        if not self.path.exists():
            return False
        changed = False
        with self._db(write=True) as db:
            for record in db.execute("SELECT * FROM products").fetchall():
                try:
                    changed |= self._capture(db, dict(record))
                except ValueError:
                    if not record["missing"]:
                        db.execute("UPDATE products SET missing=1 WHERE id=?", (record["id"],))
                        changed = True
        return changed

    def remove(self, product_id):
        if not isinstance(product_id, str) or not re.fullmatch("[a-f0-9]{32}", product_id) or not self.path.exists():
            raise FileNotFoundError("Tracked product not found.")
        with self._db(write=True) as db:
            if not db.execute("DELETE FROM products WHERE id=?", (product_id,)).rowcount:
                raise FileNotFoundError("Tracked product not found.")
            _collect(db)

    def read_version(self, product_id, revision: int) -> tuple[str, bytes]:
        if (not isinstance(product_id, str) or not re.fullmatch("[a-f0-9]{32}", product_id)
                or type(revision) is not int or not 1 <= revision < 2**63 or not self.path.exists()):
            raise FileNotFoundError("Version not found.")
        with self._db() as db:
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                raise FileNotFoundError("Version not found.")
            item = db.execute("""SELECT name,content FROM versions JOIN copies USING(digest)
                               WHERE product=? AND revision=?""", (product_id, revision)).fetchone()
            if not item:
                raise FileNotFoundError("Version not found.")
            return item["name"], item["content"]
