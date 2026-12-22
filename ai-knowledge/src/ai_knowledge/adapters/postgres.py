"""M2 vector storage, using already computed vectors. No LLM, gateway, or model dependencies."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import math
from time import monotonic
import asyncpg

from ..contracts import Evidence, RetrievalResult, Rejected


@dataclass(frozen=True)
class VectorSpace:
    profile: str
    model: str
    revision: str
    dimensions: int
    normalization: str
    preprocessing: str
    query_instruction: str


def encode_vector(values, dimensions):
    if (len(values) != dimensions or not any(values) or not all(
            type(x) in (int,float) and math.isfinite(x) for x in values)):
        raise ValueError("Invalid query vector")
    return json.dumps(values,allow_nan=False,separators=(',',':'))


_KEYS = ('tenant','avatar','actor','scope','identity','policy','shared','private','manage','mr','mw')
_SETUP = "SELECT " + ",".join(f"set_config('ak.{key}',${i}::text,true)" for i,key in enumerate(_KEYS,1))
_CATALOG = "SELECT * FROM ak.catalog() ORDER BY base"
_NEAREST = """
 WITH query_vector AS MATERIALIZED (SELECT $1::text::public.vector AS v),
 top_chunks AS MATERIALIZED (
 SELECT e.tenant,e.base,e.chunk,(e.embedding <=> (SELECT v FROM query_vector)) AS distance
 FROM ak.embedding e
 WHERE e.tenant=$2 AND e.profile=$3 AND e.base=ANY($4::text[])
 ORDER BY distance,e.base,e.chunk LIMIT $5
 )
 SELECT t.base,t.chunk,t.distance,c.body,c.page,v.title,d.source,c.version
 FROM top_chunks t JOIN ak.chunk c USING(tenant,base,chunk)
 JOIN ak.document_version v USING(tenant,base,document,version)
 JOIN ak.document d USING(tenant,base,document)
 ORDER BY t.distance,t.base,t.chunk
"""


class PostgresKnowledge:
    def __init__(self,pool):
        self.pool = pool

    @classmethod
    async def connect(cls, *, max_size=4, **options):
        pool = await asyncpg.create_pool(min_size=1,max_size=max_size,**options)
        try:
            async with pool.acquire() as conn:
                safe = await conn.fetchval("""SELECT rolname IN ('m2_app','m2_editor') AND
                    NOT rolsuper AND NOT rolbypassrls AND NOT pg_has_role(current_user,'m2_owner','MEMBER')
                    FROM pg_roles WHERE rolname=current_user""")
                if not safe:
                    raise PermissionError("Only dedicated non-owner roles are supported")
        except BaseException:
            await pool.close()
            raise
        return cls(pool)

    async def close(self):
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self,ctx,*,write=False):
        ctx.check()
        values = [ctx.tenant_id,ctx.avatar_id,ctx.principal_id,ctx.scope,ctx.identity_kind,
                  str(ctx.policy_version)]
        values.extend("1" if ctx.allows(g) else "0" for g in (
            "shared_read","knowledge_read","knowledge_manage","memory_read","memory_write"))
        async with asyncio.timeout(ctx.deadline-monotonic()):
            async with self.pool.acquire() as db:
                async with db.transaction(readonly=not write):
                    await db.execute(_SETUP,*values)
                    if not await db.fetchval("SELECT ak.authenticated()"):
                        raise Rejected("forbidden")
                    ctx.check()
                    yield db
                    ctx.check()

    async def catalog(self,ctx):
        async with self.transaction(ctx) as db:
            return [dict(r) for r in await db.fetch(_CATALOG)]

    async def publish(self,ctx,base,release):
        ctx.check("knowledge_manage")
        async with self.transaction(ctx,write=True) as db:
            await db.execute("SELECT ak.publish($1,$2)",base,release)

    async def search_vector(self,ctx,space,vector,*,limit=6):
        """Exact cosine top-k within the authorized release set and one immutable profile."""
        start = monotonic()
        out = RetrievalResult(ctx.trace_id)
        try:
            ctx.check(turn=True)
            if type(limit) is not int or not 1 <= limit <= 100:
                raise ValueError("Invalid limit")
            if not any(ctx.allows(k) for k in ("shared_read","knowledge_read")):
                raise Rejected("forbidden")
            encoded = encode_vector(vector,space.dimensions)
            async with self.transaction(ctx) as db:
                catalog = await db.fetch(_CATALOG)
                total = sum(r["chunk_count"] for r in catalog)
                selected = [r for r in catalog if all(r[k]==v for k,v in vars(space).items())]
                n = sum(r["chunk_count"] for r in selected)
                out.coverage = dict(rows=total, comparable=n, skipped=total-n,
                                    releases={r["base"]:r["release"] for r in selected})
                if not total:
                    out.status = "empty"
                    return out
                if not n:
                    out.status = "partial"
                    return out
                ctx.check()
                rows = await db.fetch(_NEAREST,encoded,ctx.tenant_id,space.profile,
                                      [r["base"] for r in selected],limit)
                ctx.check()
                # READ COMMITTED rechecks revocation, expiry and publication changes before returning.
                # A nonempty catalog itself proves current access through the release policy.
                if catalog != await db.fetch(_CATALOG):
                    raise Rejected("cancelled")
            ctx.check()
            out.evidence = [Evidence(r["base"]+"/"+r["chunk"],r["title"],r["body"],1-r["distance"],
                                     r["source"],r["page"],r["version"]) for r in rows]
            out.status = "partial" if total!=n else ("ok" if rows else "no_match")
        except Rejected as exc:
            out.status = exc.status
            out.coverage = {}
        except TimeoutError:
            out.status = "timeout"
            out.coverage = {}
        except (asyncpg.PostgresError,asyncpg.InterfaceError,OSError):
            out.status = "unavailable"
            out.coverage = {}
        finally:
            out.elapsed_ms = round((monotonic()-start)*1000,3)
        return out
