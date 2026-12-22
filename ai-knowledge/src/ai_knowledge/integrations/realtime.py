def to_legacy(result):
    status = result.status
    if status in {"cancelled", "disabled"}:
        return dict(status="disabled", matches=[])
    if status in {"timeout", "unavailable", "forbidden"} or (status == "partial" and not result.evidence):
        return dict(status="unavailable", matches=[], message="检索失败，不能据此编造内容")
    matches = [dict(id=e.chunk_id, title=e.title, content=e.content, score=e.score) for e in result.evidence]
    value = dict(status="ok" if status == "partial" else status, matches=matches,
                 embedding_calls=result.embedding_calls, rerank_calls=result.rerank_calls)
    if status == "partial":
        value["message"] = "仅检索了部分可比资料，不能据此推断其他资料不存在"
    return value
