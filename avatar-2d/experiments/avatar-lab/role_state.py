"""A single local coordinator. Durable pointer changes never replace the visitor ledger."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

from role_manifest import Manifest, validate_role


class Conflict(RuntimeError):
    pass


class RevisionUnavailable(Conflict):
    """Only this local revision failed validation. Other roles can still be listed."""


def plain_file(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("Invalid state file")
    return path


class State:
    def __init__(self, location, index_name):
        self.path = Path(location).absolute()
        if self.path.is_symlink() or getattr(self.path, "is_junction", lambda: False)():
            raise ValueError("Invalid state folder")
        self.path.mkdir(parents=True, exist_ok=True)
        self.lock = plain_file(self.path / "studio.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise Conflict("Another studio owns this folder") from None
        self.db = None
        try:
            db_path = plain_file(self.path / "studio.sqlite3")
            if not db_path.exists() and any(f.name != "studio.lock" for f in self.path.iterdir()):
                raise ValueError("Use an empty studio folder")
            self.db = sqlite3.connect(db_path)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.row_factory = sqlite3.Row
            self._initialize(index_name)
        except BaseException:
            self.close()
            raise

    def _initialize(self, index_name):
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS studio (version INTEGER, embedding TEXT);
            CREATE TABLE IF NOT EXISTS roles (
                role TEXT PRIMARY KEY, current INTEGER, previous INTEGER, staged INTEGER,
                revision INTEGER, running INTEGER, ledger TEXT);
            CREATE TABLE IF NOT EXISTS versions (
                role TEXT, version INTEGER, manifest TEXT, book TEXT UNIQUE, digest TEXT,
                PRIMARY KEY(role, version));
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, utc TEXT, role TEXT, version INTEGER, operation TEXT,
                session TEXT, status TEXT, elapsed_ms REAL);
            CREATE INDEX IF NOT EXISTS role_events ON events(role, id);
        """)
        with self.db:
            if not self.db.execute("SELECT 1 FROM studio").fetchone():
                self.db.execute("INSERT INTO studio VALUES (1, ?)", (index_name,))
            if [tuple(r) for r in self.db.execute("SELECT * FROM studio")] != [(1, index_name)]:
                raise Conflict("Choose the original embedding index or an empty folder")

    def file(self, identifier):
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise ValueError("Invalid resource")
        return plain_file(self.path / (identifier + ".sqlite3"))

    def row(self, role):
        r = self.db.execute("SELECT * FROM roles WHERE role=?", (validate_role(role),)).fetchone()
        if r is None:
            raise KeyError(role)
        return dict(r)

    def list(self):
        return [v[0] for v in self.db.execute("SELECT role FROM roles ORDER BY role")]

    def version(self, role, number):
        record = self.db.execute("SELECT * FROM versions WHERE role=? AND version=?",
                                 (role, number)).fetchone()
        if record is None:
            raise RevisionUnavailable("Missing revision")
        try:
            spec = Manifest.parse(json.loads(record["manifest"]))
        except (TypeError, ValueError, RecursionError):
            raise RevisionUnavailable("Unreadable revision") from None
        if (spec.role != role or self.digest(spec) != record["digest"]):
            raise RevisionUnavailable("Altered revision")
        return spec, record["book"]

    def preview(self, role, number):
        """Never substitute unverified fields or another version for an unreadable one."""
        try:
            return self.version(role, number)[0]
        except RevisionUnavailable:
            return None

    @staticmethod
    def digest(spec):
        return hashlib.sha256(spec.canonical().encode()).hexdigest()

    def _append(self, role, version, operation, session="", status="ok", elapsed_ms=0.):
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?)",
                        (now, role, version, operation, session, status, elapsed_ms))

    def record(self, *args):
        with self.db:
            self._append(*args)

    def events(self, role, limit=40):
        self.row(role)
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE role=? ORDER BY id DESC LIMIT ?", (role, limit))]

    def history(self, role, limit=32):
        info = self.row(role)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid history size")
        numbers = {r[0] for r in self.db.execute(
            "SELECT version FROM versions WHERE role=? ORDER BY version DESC LIMIT ?", (role, limit))}
        numbers.update(info[k] for k in ("current", "previous", "staged") if info[k])
        result = []
        for version in sorted(numbers, reverse=True):
            spec = self.preview(role, version)
            if spec is None:
                result.append(dict(version=version, unavailable=True))
                continue
            result.append(dict(version=version, digest=self.digest(spec)[:12], name=spec.name,
                               model=spec.model, voice=spec.voice, look=spec.look,
                               articles=len(spec.articles), tools=len(spec.tools)))
        return result

    def next_version(self, role):
        # A missing draft must not cause its number (or knowledge scope) to be
        # reused. The creation event was written in the same durable transaction.
        return self.db.execute("""
            SELECT MAX(
                COALESCE((SELECT MAX(version) FROM versions WHERE role=?), 0),
                COALESCE((SELECT MAX(version) FROM events
                          WHERE role=? AND operation IN ('create','stage')), 0)
            ) + 1
        """, (role, role)).fetchone()[0]

    def insert(self, spec, number, book, ledger, revision):
        with self.db:
            self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?)",
                            (spec.role, number, spec.canonical(), book, self.digest(spec)))
            if ledger:
                self.db.execute("INSERT INTO roles VALUES(?, ?, NULL, NULL, 1, 0, ?)",
                                (spec.role, number, ledger))
                self._append(spec.role, number, "create")
            else:
                self._update(spec.role, revision, "staged=?", (number,))
                self._append(spec.role, number, "stage")

    def _update(self, role, revision, columns, params):
        change = self.db.execute("UPDATE roles SET revision=revision+1, " + columns +
                                 " WHERE role=? AND revision=?", (*params, role, revision))
        if change.rowcount != 1:
            raise Conflict("State changed")

    def point(self, role, old, action, version, running):
        with self.db:
            if action in ("activate", "rollback"):
                self._update(role, old["revision"], "previous=current, current=?, staged=NULL",
                             (version,))
            elif action in ("start", "stop"):
                self._update(role, old["revision"], "running=?", (int(running),))
            else:
                raise ValueError("Unsupported action")
            self._append(role, version, action)

    def close(self):
        if self.db:
            self.db.close()
        self.lock.close()
