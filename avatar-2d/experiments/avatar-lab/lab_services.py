"""Offline reader and business ports. No real role identifiers or network clients."""
import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
import math
from pathlib import Path
import sqlite3
import sys
from time import monotonic
from unicodedata import normalize
from uuid import uuid4

LAB = Path(__file__).resolve().parent
sys.path[:0] = [str(LAB.parent / "qwen-realtime-v2"),
                str(LAB.parents[2] / "ai-knowledge/src")]
from ai_knowledge import KnowledgeSDK, RequestContext
from ai_knowledge.adapters.sqlite import SQLiteStore, initialize_empty
from ai_knowledge.contracts import Evidence, Rejected, RetrievalResult
from ai_knowledge.sdk import Workers

TENANT = "fictional-studio"
SHARED = "curator:catalogue"


def key(text):
    return " ".join(normalize("NFKC", text).casefold().split()).rstrip("。?! ")


class CharacterIndex:
    """Small deterministic offline fallback. No downloads and no cloud keys."""
    name = "lab-char-v1"

    async def embed(self, text, row_models=None):
        vector = [0.] * 512
        for c in key(text):
            if c.isalnum():
                vector[ord(c) % len(vector)] += 1
        return self.name, vector

    async def rerank(self, query, docs, ctx):
        tokens = set(key(query))
        scored = [dict(index=i, relevance_score=len(tokens & set(key(t))) / max(1, len(tokens)))
                  for i, t in enumerate(docs)]
        return self.name, sorted(scored, key=lambda x: -x["relevance_score"])


class BgeIndex:
    """Use the existing CPU M3.1 encoders, explicitly selected at startup."""
    def __init__(self, root):
        from ai_knowledge.adapters.onnx_local import LocalModel, CROSS
        self.encoder, self.rank = LocalModel(root), LocalModel(root, CROSS)
        self.name = self.encoder.space.profile

    async def embed(self, text, row_models=None):
        vec = await asyncio.to_thread(self.encoder.embed, text, query=row_models is not None)
        return self.name, vec

    async def rerank(self, query, docs, ctx):
        scores = []
        for i, text in enumerate(docs):
            ctx.check()
            logit = await asyncio.to_thread(self.rank.score, query, text)
            scores.append(dict(index=i, relevance_score=1/(1+math.exp(-max(-60., logit)))))
        return self.rank.revision, sorted(scores, key=lambda x: -x["relevance_score"])


def owner_stamp(path, owner, *, create):
    if create:
        initialize_empty(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Missing or linked store")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True)) as db, db:
        if create:
            db.execute("CREATE TABLE lab_owner(owner TEXT NOT NULL)")
            db.execute("INSERT INTO lab_owner VALUES (?)", (owner,))
        if db.execute("SELECT owner FROM lab_owner").fetchall() != [(owner,)]:
            raise ValueError("Store does not match role and resource")


class LabStore(SQLiteStore):
    """Verify the database in the same transaction that reads or modifies it."""
    def __init__(self, role, path, workers, stamp):
        super().__init__(TENANT, {role: path}, SHARED, workers)
        self._stamp = stamp

    async def access(self, ctx, fn, write=False):
        def checked(db):
            rows = db.execute("SELECT owner FROM lab_owner LIMIT 2").fetchall()
            if len(rows) != 1 or rows[0][0] != self._stamp:
                raise Rejected("forbidden")
            return fn(db)
        return await super().access(ctx, checked, write)


async def open_store(path, role, kind, index, *, create=False, articles=()):
    """Only trusted, pre-resolved locations. Never create an empty replacement on read."""
    stamp = "/".join((TENANT, role, kind, index.name))
    await asyncio.to_thread(owner_stamp, path, stamp, create=create)
    workers = Workers()
    try:
        store = LabStore(role, path, workers, stamp)
    except BaseException:
        workers.pool.shutdown(wait=False, cancel_futures=True)
        raise
    sdk = KnowledgeSDK(store, index, workers)
    try:
        if create and articles:
            turn = uuid4().hex
            ctx = RequestContext(TENANT, role, "curator", "catalogue", "seed", turn, turn,
                                 "manager", frozenset({"knowledge_manage", "shared_manage"}),
                                 monotonic() + 60, turn_id=turn)
            for title, content in articles:
                await sdk.knowledge.add_text(ctx, title, content)
        return sdk
    except BaseException:
        await sdk.close()
        raise


class Catalogue:
    """M3.1 search interface on a single lab snapshot. Recheck the visible source on FAQ hits."""
    def __init__(self, sdk, role, revision, approved):
        self.sdk, self.role, self.revision = sdk, role, revision
        self.faq = {key(q): answer for q, answer in approved}
        self.approved = frozenset((q, answer) for q, answer in approved)
        if len(self.faq) != len(approved) or "" in self.faq:
            raise ValueError("Ambiguous approved question")

    async def verify(self, articles):
        token = uuid4().hex
        ctx = RequestContext(TENANT, self.role, "probe", "lab", token, token, token,
                             "visitor", frozenset({"shared_read"}), monotonic()+5,
                             turn_id=token, revision=self.revision)
        async with self.sdk.operation(ctx):
            rows = await self.sdk.store.list_visible(ctx, "knowledge")
        if sorted((r["title"], r["content"]) for r in rows) != sorted(articles):
            raise ValueError("Catalogue differs from its manifest")

    async def search(self, ctx, query, *, rerank=True):
        ctx.check("shared_read", turn=True)
        if (ctx.avatar_id, ctx.revision) != (self.role, self.revision):
            raise Rejected("forbidden")
        normalized = key(query)
        if normalized in self.faq:
            async with self.sdk.operation(ctx):
                rows = await self.sdk.store.list_visible(ctx, "knowledge")
            ctx.check()
            hits = [r for r in rows if key(r["title"]) == normalized
                    and r["content"] == self.faq[normalized]
                    and (r["title"], r["content"]) in self.approved]
            if len(hits) == 1:
                row = hits[0]
                item = Evidence(row["id"], row["title"], row["content"], 1.,
                                self.role, version=str(self.revision))
                return RetrievalResult(ctx.trace_id, "ok", [item], {"route": "faq"})
            return RetrievalResult(ctx.trace_id, "no_match")
        result = await self.sdk.knowledge.search(ctx, query)
        if any((item.title, item.content) not in self.approved for item in result.evidence):
            raise Rejected("unavailable")
        return result


@dataclass(frozen=True, slots=True)
class Visitor:
    """Minted by a trusted local host. Never parsed from an HTTP body."""
    subject: str
    verified: bool
    tools: frozenset[str] = frozenset()


class LabPort:
    """Local transcript simulator, also used for the offline Fay contract."""
    def __init__(self, ctx_role, name, introduction, tools):
        self.role, self.name = ctx_role, name
        self.introduction, self.tools = introduction, dict(tools)
        self.calls = Counter()

    def check(self, ctx, operation):
        ctx.check(turn=True)
        if ctx.avatar_id != self.role or ctx.tenant_id != TENANT:
            raise Rejected("forbidden")
        self.calls[operation] += 1

    async def persona(self, ctx):
        self.check(ctx, "persona")
        return self.introduction

    async def tool(self, ctx, tool, question):
        self.check(ctx, "tool")
        ctx.check("tool:" + tool)
        if tool not in self.tools:
            raise Rejected("forbidden")
        return self.tools[tool]

    async def answer(self, ctx, prompt, question, source, evidence, tool_result):
        self.check(ctx, "answer")
        if source == "tool":
            return tool_result
        if source == "memory":
            return evidence[0].content if evidence else "没有找到这位访客的相关记忆。"
        if key(question) in ("你好", "你是谁", "自我介绍"):
            return f"你好，我是{self.name}。{prompt}"
        if source == "faq":
            return evidence[0].content
        if not evidence:
            return "本角色的资料里没有匹配内容。"
        return "相关资料摘录 · " + evidence[0].content
