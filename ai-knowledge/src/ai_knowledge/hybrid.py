"""Chinese recall for a trusted service. No inference or SQL for known greetings."""
import asyncio
from collections import OrderedDict
from time import monotonic, perf_counter
import re
import unicodedata

import asyncpg
from .contracts import Evidence, RetrievalResult, Rejected
from .adapters.postgres import _CATALOG, _NEAREST, encode_vector

_FAQ = """
 SELECT f.base,f.chunk,f.answer,v.title,d.source,c.page,c.version
 FROM ak.faq f JOIN ak.chunk c USING(tenant,base,chunk)
 JOIN ak.document_version v USING(tenant,base,document,version)
 JOIN ak.document d USING(tenant,base,document)
 WHERE f.tenant=$1 AND f.normalized=$2 LIMIT 2
"""
_LEX = """
 WITH q AS (SELECT to_tsquery('simple',$1) AS query)
 SELECT c.base,c.chunk,c.body,c.version,c.page,v.title,d.source,
 ts_rank_cd(l.terms,q.query,32) AS relevance
 FROM ak.lexeme l JOIN ak.chunk c USING(tenant,base,chunk)
 JOIN ak.document_version v USING(tenant,base,document,version)
 JOIN ak.document d USING(tenant,base,document),q
 WHERE l.tenant=$2 AND l.terms @@ q.query
 ORDER BY relevance DESC,c.base,c.chunk LIMIT 12
"""
_GREETINGS = frozenset("你好 您好 嗨 早上好 晚上好 谢谢 谢谢你 不客气 再见 拜拜 hello hi".split())


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("。?! ").strip()


def terms(text):
    tokens = []
    for word in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", normalize(text)):
        if word.isascii() or len(word) == 1:
            tokens.append(word[:64])
        else:
            tokens.extend(word[i:i+2] for i in range(len(word)-1))
    return tokens


def passage(text, doc, width=56):
    """A short window near the strongest lexical match, only for reranking."""
    query = set(terms(text))
    body = doc.content
    starts = range(0,max(1,len(body)-width+1),width//2)
    windows = [body[i:i+width] for i in starts]
    windows.append(body[-width:])
    return doc.title[:22]+"\n"+max(windows,key=lambda s:len(query.intersection(terms(s))))


def fuse(dense, lexical):
    scores, records = {}, {}
    for weight, rows in ((1., dense), (.75, lexical)):
        for rank, row in enumerate(rows):
            key = row["base"], row["chunk"]
            records[key] = row
            scores[key] = scores.get(key, 0) + weight / (8 + rank)
    return [Evidence("/".join(key), r["title"], r["body"], scores[key], r["source"],
                     r["page"], r["version"])
            for key in sorted(scores, key=scores.get, reverse=True) if (r := records[key])]


class HybridSearch:
    """Short transactions around inference. One instance belongs to one dialogue loop."""
    def __init__(self, store, encoder, ranker=None, *, capacity=256, ttl=30., rank_timeout=.16):
        if capacity < 0 or ttl < 0:
            raise ValueError("Invalid cache settings")
        self.store, self.encoder, self.ranker = store, encoder, ranker
        self.capacity, self.ttl, self.rank_timeout = capacity, ttl, rank_timeout
        self.cache = OrderedDict()
        self._slots = asyncio.Semaphore(2)
        self._ranking = asyncio.Semaphore(1)

    async def _infer(self, fn, *args, ranking=False):
        # Bound running jobs even when a caller times out during native inference.
        slots = self._ranking if ranking else self._slots
        await slots.acquire()
        job = asyncio.create_task(asyncio.to_thread(fn,*args))
        def release(done):
            slots.release()
            if not done.cancelled():
                done.exception()
        job.add_done_callback(release)
        return await asyncio.shield(job)

    async def _rank(self, ctx, text, docs, out):
        def run():
            return [self.ranker.score(text,passage(text,d)) for d in docs[:2]]
        if not self.ranker or len(docs) < 2:
            return docs
        budget = min(self.rank_timeout, ctx.deadline-monotonic()-.02)
        if budget < .01 or self._ranking.locked() or len(text)>80:
            out.coverage["rerank"] = "skipped"
            return docs
        out.rerank_calls = 1
        try:
            scores = await asyncio.wait_for(self._infer(run,ranking=True),budget)
        except (TimeoutError, ValueError, RuntimeError, OSError):
            out.coverage["rerank"] = "fallback"
            return docs
        out.coverage["rerank"] = "applied"
        # Scores in Evidence remain reciprocal rank fusion scores.
        return [docs[i] for i in sorted(range(len(scores)),key=scores.__getitem__,reverse=True)]+docs[2:]

    async def match_faq(self, ctx, query):
        return await self.search(ctx,query,faq_only=True)

    async def search(self, ctx, query, *, faq_only=False, rerank=False, use_cache=True):
        result = RetrievalResult(ctx.trace_id)
        started = perf_counter()
        try:
            ctx.check(turn=True)
            if not (ctx.allows("shared_read") or ctx.allows("knowledge_read")):
                raise Rejected("forbidden")
            if not isinstance(query,str) or len(query)>512 or "\x00" in query:
                raise Rejected("not_requested")
            text = normalize(query)
            if not text or text in _GREETINGS:
                raise Rejected("not_requested")
            async with asyncio.timeout_at(asyncio.get_running_loop().time()+ctx.deadline-monotonic()):
                await self._lookup(ctx,text,faq_only,rerank,use_cache,result)
            ctx.check()
        except Rejected as exc:
            result = RetrievalResult(ctx.trace_id,status=exc.status)
        except TimeoutError:
            result = RetrievalResult(ctx.trace_id,status="timeout")
        except (asyncpg.PostgresError,asyncpg.InterfaceError,OSError,RuntimeError,ValueError):
            result = RetrievalResult(ctx.trace_id,status="unavailable")
        result.elapsed_ms = round(1000*(perf_counter()-started),3)
        return result

    async def _lookup(self,ctx,text,faq_only,rerank,use_cache,out):
        async with self.store.transaction(ctx) as db:
            catalog = await db.fetch(_CATALOG)
            if not catalog:
                out.status = "empty"
                return
            faq = await db.fetch(_FAQ,ctx.tenant_id,text)
            if len(faq)==1:
                r = faq[0]
                if catalog != await db.fetch(_CATALOG):
                    raise Rejected("cancelled")
                out.status = "ok"
                out.coverage = {"route":"faq"}
                out.evidence = [Evidence(r["base"]+"/"+r["chunk"],r["title"],r["answer"],1.,
                                         r["source"],r["page"],r["version"])]
                return
            if faq_only:
                out.status = "no_match"
                return
            space = self.encoder.space
            bases = [r["base"] for r in catalog if all(r[k]==v for k,v in vars(space).items())]
            key = (ctx.tenant_id,ctx.avatar_id,ctx.principal_id,ctx.scope,ctx.identity_kind,
                   ctx.policy_version,ctx.grants,ctx.mode,tuple(tuple(r) for r in catalog),
                   space,rerank,getattr(self.ranker,"revision",None),text)
            cached = self.cache.get(key) if use_cache else None
            if cached and cached[0] > monotonic():
                if catalog != await db.fetch(_CATALOG):
                    raise Rejected("cancelled")
                self.cache.move_to_end(key)
                out.status, out.evidence, out.coverage = cached[1],list(cached[2]),dict(cached[3])
                out.cache_hit = True
                return
        out.coverage = {"route":"hybrid","dense_bases":len(bases),"bases":len(catalog)}
        tokens = list(dict.fromkeys(terms(text)))[:64]
        dense, lexical, encoded = [], [], None
        if bases:
            ctx.check()
            out.embedding_calls = 1
            encoded = encode_vector(await self._infer(self.encoder.embed,text),space.dimensions)
        async with self.store.transaction(ctx) as db:
            if catalog != await db.fetch(_CATALOG):
                raise Rejected("cancelled")
            if encoded:
                dense = await db.fetch(_NEAREST,encoded,ctx.tenant_id,space.profile,bases,12)
            if tokens:
                lexical = await db.fetch(_LEX," | ".join(tokens),ctx.tenant_id)
        ctx.check()
        docs = fuse(dense,lexical)
        if rerank:
            docs = await self._rank(ctx,text,docs,out)
        ctx.check()
        if [dict(r) for r in catalog] != await self.store.catalog(ctx):
            raise Rejected("cancelled")
        out.evidence = docs[:6]
        out.status = "partial" if len(bases)!=len(catalog) else ("ok" if docs else "no_match")
        if use_cache and self.capacity and out.coverage.get("rerank") not in {"fallback","skipped"}:
            self.cache[key] = (monotonic()+self.ttl,out.status,tuple(out.evidence),dict(out.coverage))
            self.cache.move_to_end(key)
            while len(self.cache)>self.capacity:
                self.cache.popitem(last=False)
