"""Existing SQLite files only. Creation is an explicit offline setup step."""
import json
import sqlite3
import time
import uuid
from pathlib import Path

from ..contracts import CapabilitySnapshot, Rejected


def initialize_empty(path):
    path = Path(path)
    path.touch(exist_ok=False)
    db = sqlite3.connect(path)
    try:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE documents(id TEXT PRIMARY KEY,kind TEXT,user TEXT,title TEXT,
                content TEXT,model TEXT,vector TEXT,created REAL,turn_id TEXT);
            CREATE UNIQUE INDEX memory_turn ON documents(kind,user,turn_id) WHERE kind='memory';
        """)
    finally:
        db.close()


class SQLiteStore:
    def __init__(self, tenant, paths, shared_user, workers, generation=None, changed=None):
        self.tenant = tenant
        self.paths = {key: Path(value).resolve(strict=True).as_uri() + "?mode=rw"
                      for key, value in paths.items()}
        if not tenant or not shared_user or not paths or len(set(self.paths.values())) != len(paths):
            raise ValueError("Invalid role mapping")
        self.shared = shared_user
        self.workers = workers
        self.versions = dict.fromkeys(paths, 0)
        self.generation = generation or self.versions.get
        self.changed = changed or self._changed
        for path in self.paths.values():
            db = sqlite3.connect(path, uri=True)
            try:
                db.execute("SELECT id,kind,user,title,content,model,vector,created,turn_id FROM documents LIMIT 0")
                if not any(r[1] == 'memory_turn' and r[2] and r[4]
                           for r in db.execute("PRAGMA index_list(documents)")):
                    raise ValueError("Missing memory_turn index")
                if [r[2] for r in db.execute("PRAGMA index_info(memory_turn)")] != ['kind','user','turn_id']:
                    raise ValueError("Invalid memory_turn index")
            finally:
                db.close()

    def _changed(self, aid):
        self.versions[aid] += 1

    def validate(self, ctx):
        ctx.check()
        if ctx.tenant_id != self.tenant or ctx.avatar_id not in self.paths:
            raise Rejected("forbidden")

    @staticmethod
    def owner(ctx):
        # Legacy default keys without a suffix are retained for local integrations.
        if ':' in ctx.principal_id or ':' in ctx.scope or (ctx.legacy_unscoped and ctx.scope != 'default'):
            raise Rejected("forbidden")
        return ctx.principal_id if ctx.legacy_unscoped else ctx.principal_id + ':' + ctx.scope

    def owners(self, ctx, kind):
        if kind not in ('knowledge','memory'):
            raise Rejected("forbidden")
        owners = []
        if ctx.allows(kind + '_read'):
            owners.append(self.owner(ctx))
        if kind == 'knowledge' and ctx.allows('shared_read') and self.shared not in owners:
            owners.append(self.shared)
        return owners

    def _transaction(self, ctx, fn, write):
        self.validate(ctx)
        db = sqlite3.connect(self.paths[ctx.avatar_id], uri=True,
                             timeout=max(0, min(.5, ctx.deadline-time.monotonic())))
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                self.workers.check(ctx)
                value = fn(db)
                self.workers.check(ctx)
            if write and value:
                self.changed(ctx.avatar_id)
            return value
        finally:
            db.close()

    async def access(self, ctx, fn, write=False):
        return await self.workers.run(ctx, self._transaction, ctx, fn, write)

    @staticmethod
    def where(owners):
        return "kind=? AND user IN (" + ",".join("?" for _ in owners) + ")"

    async def probe(self, ctx):
        def read(db):
            def state(kind):
                owners = self.owners(ctx, kind)
                if not owners:
                    return 'disabled'
                found = db.execute("SELECT 1 FROM documents WHERE " + self.where(owners) +
                                   " LIMIT 1", (kind, *owners)).fetchone()
                return 'available' if found else 'empty'
            return CapabilitySnapshot(state('knowledge'), state('memory'),
                                      ctx.allows("memory_write"), self.generation(ctx.avatar_id))
        return await self.access(ctx, read)

    async def list_visible(self, ctx, kind):
        owners = self.owners(ctx, kind)
        if not owners:
            raise Rejected("forbidden")
        sql = "SELECT * FROM documents WHERE " + self.where(owners) + " ORDER BY created DESC LIMIT 1000"
        return await self.access(ctx, lambda db: [dict(row) for row in db.execute(sql, (kind, *owners))])

    async def summary(self, ctx):
        def read(db):
            docs, counts, audit = [], {}, []
            for kind in ('knowledge', 'memory'):
                owners = self.owners(ctx, kind)
                counts[kind] = 0
                if owners:
                    where = self.where(owners)
                    args = (kind, *owners)
                    if kind == 'knowledge':
                        docs = [dict(r) for r in db.execute("SELECT id,title,created FROM documents WHERE "
                                                           + where + " ORDER BY created DESC", args)]
                        counts[kind] = len(docs)
                    else:
                        counts[kind] = db.execute("SELECT COUNT(*) FROM documents WHERE " + where, args).fetchone()[0]
            if self.owner(ctx) == self.shared:
                counts = {k:v for k,v in counts.items() if v}
            if ctx.identity_kind == "manager" and ctx.allows("audit_role") and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'").fetchone():
                audit = [dict(r) for r in db.execute(
                    "SELECT created,turn_id,event,data FROM audit ORDER BY id DESC LIMIT 30")]
            return dict(counts=counts, knowledge_documents=docs, audit=audit)
        return await self.access(ctx, read)

    def _insert(self, db, ctx, kind, item):
        key = uuid.uuid4().hex
        title, content, model, vector = item
        sql = "INSERT INTO documents(id,kind,user,title,content,model,vector,created,turn_id) VALUES(?,?,?,?,?,?,?,?,?)"
        if kind == "memory":
            sql += " ON CONFLICT(kind,user,turn_id) WHERE kind='memory' DO NOTHING"
        cur = db.execute(sql, (key, kind, self.owner(ctx), title, content, model,
                               json.dumps(vector, allow_nan=False), time.time(),
                               ctx.turn_id if kind == "memory" else ""))
        return key if cur.rowcount else None

    async def insert_chunks(self, ctx, items):
        ctx.check("knowledge_manage")
        if self.owner(ctx) == self.shared:
            ctx.check("shared_manage")
        return await self.access(ctx, lambda db: [self._insert(db, ctx, "knowledge", i) for i in items], True)

    async def insert_memory_once(self, ctx, item):
        ctx.check("memory_write", turn=True)
        return await self.access(ctx, lambda db: bool(self._insert(db, ctx, "memory", item)), True)

    async def delete_owned_or_managed(self, ctx, identifier):
        owners = []
        if ctx.allows("knowledge_manage") and self.owner(ctx) != self.shared:
            owners.append(self.owner(ctx))
        if ctx.allows("shared_manage"):
            owners.append(self.shared)
        if not owners:
            return False
        sql = "DELETE FROM documents WHERE id=? AND " + self.where(owners)
        return await self.access(ctx, lambda db: bool(db.execute(sql, (identifier,"knowledge",*owners)).rowcount), True)
