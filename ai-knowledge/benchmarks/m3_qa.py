"""Run labeled questions, no external models. Save timings and source IDs, not business bodies."""
import asyncio
import json
import math
import sqlite3
import sys
from time import perf_counter
from m3_lab import (ROOT, BGE, CROSS, E5, LocalModel, PostgresKnowledge, HybridSearch,
                    admin, options, identity, source, migrate, provision, CASES, FAQ, UNKNOWN, faq_rows)
from ai_knowledge.retrieval import rank
from ai_knowledge.integrations.fay import FayQuestions, FayReadAdapter


def stats(values):
    return {"n":len(values), **{f"p{p}":round(sorted(values)[math.ceil(len(values)*p/100)-1],3)
                                for p in (50,95,99)}}


def report(positions, times):
    return dict(top1=positions.count(1), top5=sum(1<=x<=5 for x in positions),
                ms=stats(times), ranks=positions)


async def measure(reader, rows, model, tenant, ranker=None):
    svc = HybridSearch(reader,model,ranker,rank_timeout=.21)
    ctx = identity(tenant)
    fay = FayReadAdapter(svc)
    qa = FayQuestions(fay,asyncio.get_running_loop(),lambda:identity(tenant))
    tests = [(q,rows[i]["chunk"]) for i,(_, *qs) in enumerate(CASES) for q in qs]
    result = {"profile":vars(model.space)}
    def check(ok, msg):
        if not ok:
            raise AssertionError(msg)
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE docs(id text,model text,vector text)")
        for r in rows:
            v = model.embed(r["title"]+"\n"+r["body"],query=False)
            db.execute("INSERT INTO docs VALUES(?,?,?)",(r["chunk"],model.model,json.dumps(v)))
        pos,elapsed,embedding=[],[],[]
        for q,key in tests:
            start = perf_counter()
            items = db.execute("SELECT * FROM docs LIMIT 1000").fetchall()
            t = perf_counter()
            vector = model.embed(q)
            embedding.append(1000*(perf_counter()-t))
            ranked,_ = rank(items,model.model,vector)
            elapsed.append(1000*(perf_counter()-start))
            pos.append(next((i+1 for i,r in enumerate(ranked) if r["id"]==key),0))
        result["sqlite_dense"] = report(pos,elapsed)
        result["embedding_ms"] = stats(embedding)
    for do_rank in ([False,True] if ranker else [False]):
        pos,elapsed = [],[]
        applied = 0
        for q,key in tests:
            hit = await svc.search(ctx,q,rerank=do_rank,use_cache=False)
            check(hit.status=="ok" and hit.embedding_calls==1,hit.status)
            pos.append(next((i+1 for i,e in enumerate(hit.evidence) if e.chunk_id=="studio/"+key),0))
            elapsed.append(hit.elapsed_ms)
            applied += hit.coverage.get("rerank")=="applied"
        result["rerank" if do_rank else "hybrid"] = dict(report(pos,elapsed),applied=applied)
    for q,_ in tests:
        await svc.search(ctx,q)
    hot = [await svc.search(ctx,q) for q,_ in tests]
    check(all(x.cache_hit and not x.embedding_calls and not x.rerank_calls for x in hot),"cache")
    result["cached_ms"] = stats([x.elapsed_ms for x in hot])
    faq_times = []
    for q,_,answer in faq_rows(rows):
        check(await asyncio.to_thread(qa.question,"qa",q+"？")== (answer,"qa"),"Fay question")
        for _ in range(5):
            hit=await svc.search(ctx,q)
            check(hit.evidence[0].content==answer and not hit.embedding_calls,"FAQ")
            faq_times.append(hit.elapsed_ms)
    result["faq_ms"] = stats(faq_times)
    result["unknown_faq"] = sum([int((await fay.answer(ctx,q))[0] is not None) for q in UNKNOWN])
    check(result["unknown_faq"]==0,"unapproved direct answer")
    tools = [await fay.tool(ctx,q) for q,_ in tests]
    result["fay_tools"] = sum(bool(x["matches"]) for x in tools)
    # Independently check answer-bearing spans, beyond a matching document ID.
    anchors = [
        "4楼","20平方米","经验传授、师徒学习","全国标杆赛银奖","中国矿业大学","全国标杆赛银奖",
        "5场以上","产教融合基地","秉红色通信初心","理论+实操","4名","孔亮",
        "2014年10月","中共党员12人","主要成员17人","0.5万元","大数据赋能行业应用项目","2021年",
        "智改数转","政企专业创新管理委员会","各设1名","多能互补","东区决赛三等奖","DeepSeek",
        "政企客户部经理","2025年5月","硕士研究生","专业型师徒结对","数智创新","业务骨干与技术能手"
    ]
    check(len(anchors)==len(tests),"ground truth")
    for n in (1,5):
        result["answer_span_at_"+str(n)] = sum(
            any(anchor in item["content"] and item["id"]=="studio/"+key
                for item in tool["matches"][:n])
            for anchor,tool,(_,key) in zip(anchors,tools,tests))
    result["faq_correct"] = len(FAQ)
    result["mixed_latency_ms"] = stats([x.elapsed_ms for x in await asyncio.gather(*[
        svc.search(identity(tenant),q,use_cache=False) for q,_ in tests[:4]
    ])])
    result["blocked"] = sum([int((await svc.search(identity(tenant,"xiaolin"),q)).status=="empty")
                             for q in [x[0] for x in tests]+[x[0] for x in FAQ]])
    check(result["blocked"]==35,"cross-avatar")
    bypass = [await svc.search(ctx,"你好") for _ in range(1000)]
    check(all(x.status=="not_requested" and not x.embedding_calls for x in bypass),"bypass")
    result["bypass_ms"] = stats([x.elapsed_ms for x in bypass])
    return result


async def run(name, rerank):
    model = LocalModel(ROOT/"models",name)
    ranker = LocalModel(ROOT/"models",CROSS) if rerank else None
    db=await admin()
    reader=await PostgresKnowledge.connect(**options("m2_app"))
    editor=await PostgresKnowledge.connect(**options("m2_editor"))
    try:
        await migrate(db)
        rows=await source(reader)
        tenant=await provision(db,editor,rows,model)
        result=await measure(reader,rows,model,tenant,ranker)
        result["tenant"]=tenant
        path=ROOT/(name+("-cross" if rerank else "")+".json")
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
        print(name,{k:v for k,v in result.items() if k!="profile"})
    finally:
        await reader.close()
        await editor.close()
        await db.close()


if __name__=="__main__":
    asyncio.run(run(E5 if "e5" in sys.argv else BGE,"cross" in sys.argv))
