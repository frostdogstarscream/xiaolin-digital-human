import json
import math
from time import monotonic

from .contracts import Evidence, Rejected, RetrievalResult


def validate_vector(vector):
    if not vector or not all(type(x) in (int, float) and math.isfinite(x) for x in vector):
        raise ValueError("Invalid vector")


def rank(rows, model, query):
    validate_vector(query)
    norm = math.sqrt(sum(x*x for x in query))
    coverage = dict(rows=len(rows), comparable=0, model_mismatch=0, dimension_mismatch=0,
                    possibly_truncated=len(rows) == 1000)
    candidates = []
    for row in rows:
        if row["model"] != model:
            coverage["model_mismatch"] += 1
            continue
        vec = json.loads(row["vector"])
        if len(vec) != len(query):
            coverage["dimension_mismatch"] += 1
            continue
        validate_vector(vec)
        coverage["comparable"] += 1
        denom = norm * math.sqrt(sum(x*x for x in vec))
        score = sum(a*b for a,b in zip(query,vec)) / denom if denom else 0
        if score >= .3:
            candidates.append((score, row))
    candidates.sort(key=lambda p: p[0], reverse=True)
    return [row for score,row in candidates[:20]], coverage


async def retrieve(sdk, kind, ctx, query):
    start = monotonic()
    result = RetrievalResult(ctx.trace_id)

    async def stage(name, fn, *args):
        ctx.check()
        t = monotonic()
        try:
            value = await fn(*args)
            ctx.check()
            return value
        finally:
            ctx.metric(kind + "_" + name + "_ms", round((monotonic()-t)*1000, 3))

    try:
        async with sdk.operation(ctx):
            ctx.check(turn=True)
            if not query.strip():
                result.status = "not_requested"
                return result
            rows = await stage("sql", sdk.store.list_visible, ctx, kind)
            ctx.metric(kind + "_rows", len(rows))
            if not rows:
                result.status = "empty"
                result.coverage = dict(rows=0, comparable=0)
                return result
            result.embedding_calls = 1
            model, vector = await stage("embed", sdk.models.embed, query, {r["model"] for r in rows})
            candidates, info = await stage("rank", sdk.workers.run, ctx, rank, rows, model, vector)
            result.coverage = info
            ctx.metric(kind + "_comparable", info["comparable"])
            partial = len(rows) != info["comparable"]
            if not candidates:
                result.status = "partial" if partial else "no_match"
                return result
            result.rerank_calls = 1
            rm, items = await stage("rerank", sdk.models.rerank, query, [r["content"] for r in candidates], ctx)
            matches, seen = [], set()
            for item in items:
                i, score = item["index"], float(item["relevance_score"])
                if type(i) is not int or not 0 <= i < len(candidates) or i in seen or not math.isfinite(score):
                    raise ValueError("Invalid rerank response")
                seen.add(i)
                row = candidates[i]
                if score >= .15 and len(matches) < 6:
                    matches.append(Evidence(row["id"], row["title"], row["content"], score))
            await sdk.log(ctx, kind + "_retrieved", matches=len(matches), embedding_model=model, rerank_model=rm)
            ctx.check()
            result.status = "partial" if partial else "ok"
            result.evidence = matches
    except Rejected as exc:
        result.status = exc.status
    except TimeoutError:
        result.status = "timeout"
    except Exception:
        result.status = "unavailable"
        ctx.metric(kind + "_failed", 1)
    finally:
        result.elapsed_ms = round((monotonic()-start)*1000, 3)
    return result
