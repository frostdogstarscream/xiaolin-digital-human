"""Optional in-process binding. Imported only when configured by the server."""
import logging
import time
import uuid
import weakref
from dataclasses import dataclass

from aiohttp import web
from ai_knowledge import CompletedTurn, KnowledgeSDK, RequestContext
from ai_knowledge.contracts import Rejected
from ai_knowledge.integrations.realtime import to_legacy
from capabilities import DEFAULT_ADMIN_USER, avatar_profile
from human_turn_helpers import has_leaked_tool_tag, strip_control_tags


@dataclass(frozen=True)
class Principal:
    # Supplied by a trusted, local server resolver, never by the WS/HTTP payload.
    user_key: str
    grants: frozenset[str]
    version: int = 0
    kind: str = "verified"


class HostModels:
    def __init__(self, router):
        self.router = router

    async def embed(self, text, row_models=None):
        if not row_models or 'embed' in vars(self.router):
            return await self.router.embed(text)
        return await self.router._embed_with_affinity(text, row_models=row_models)

    async def rerank(self, query, docs, ctx):
        # The SDK times the entire stage, including any 402 failover.
        items, model = await self.router._rerank(query, docs, {"id": ctx.turn_id}, "lookup")
        return model, items


class KnowledgeBridge:
    def __init__(self, router, backends, resolve):
        self.router, self.resolve = router, resolve
        if not callable(resolve):
            raise ValueError("Knowledge requires a server-side identity resolver")
        self.backends = {}
        for aid, options in backends.items():
            if aid not in router.stores or set(options) - {"knowledge_backend", "memory_backend"}:
                raise ValueError("Invalid avatar or backend setting")
            for kind in ("knowledge","memory"):
                backend = options.get(kind + "_backend", "legacy")
                if backend not in ("legacy", "sdk_sqlite"):
                    raise ValueError("Unknown backend")
                self.backends[aid,kind] = backend
        self.sdk = KnowledgeSDK.sqlite(
            tenant="local", paths={aid:s.path for aid,s in router.stores.items()},
            shared_user=DEFAULT_ADMIN_USER, models=HostModels(router),
            generation=lambda aid:router.stores[aid].generation, changed=self.changed, audit=self.audit)

    def enabled(self, aid, kind):
        return self.backends.get((aid,kind)) == "sdk_sqlite"

    def changed(self, aid):
        self.router.stores[aid].generation += 1

    def audit(self, ctx, event, **data):
        self.router.stores[ctx.avatar_id].audit(ctx.turn_id, event, avatar_id=ctx.avatar_id, **data)

    def principal(self, session, aid):
        if not session or session.closed or session.validation or aid not in self.router.stores:
            return None
        try:
            p = self.resolve(session.id, aid)
            if (isinstance(p, Principal) and p.kind in ("visitor","verified","manager")
                    and isinstance(p.grants, frozenset) and p.user_key and p.user_key.count(':') <= 1):
                return p
        except Exception:
            logging.getLogger("qwen").warning("Knowledge identity resolution failed")
        return None

    def bind(self, session, turn):
        aid = turn["avatar_id"]
        ref = weakref.ref(session)
        principal = self.principal(session, aid)
        turn["_principal"] = principal
        turn["_session"] = ref
        def revoked():
            active = ref()
            return (not active or active.closed or active.gateway.owner is not active
                    or active.current_avatar_id() != aid or principal != self.principal(active,aid))
        turn["_revoked"] = revoked

    def context(self, session, aid, turn=None, *, write=False, budget=30):
        principal = self.principal(session, aid)
        if not principal or (turn and (turn.get('_principal') != principal or turn['avatar_id'] != aid)):
            raise Rejected("forbidden")
        key, sep, scope = principal.user_key.partition(":")
        rev = turn["revision"] if turn else self.router.settings.value["revision"]
        rid = turn["id"] if turn else uuid.uuid4().hex
        trace = turn.get("trace") if turn else None

        def cancelled():
            if (session.closed or session.gateway.owner is not session or session.validation
                    or self.router.settings.value['revision'] != rev
                    or principal != self.principal(session, aid)):
                return True
            if not turn:
                return False
            return (turn.get("cancelled", False) or aid != session.current_avatar_id()
                    or (not write and (session.turn is not turn or session.epoch != turn["epoch"])))

        def metric(name, value):
            if trace:
                trace.data[name] = value

        deadline = time.monotonic() + budget
        if turn and not write:
            deadline = turn.setdefault("_lookup_deadline", deadline)
        return RequestContext("local",aid,key,scope if sep else "default",session.id,rid,rid,
                              principal.kind,principal.grants,deadline,turn_id=rid if turn else "",
                              revision=rev,epoch=session.epoch,policy_version=principal.version,
                              mode=self.router.settings.value["dialogue_mode"],cancelled=cancelled,
                              legacy_unscoped=not sep,metric=metric)

    async def refresh(self, session, aid):
        principal = self.principal(session, aid)
        key = (aid,principal,self.router.stores[aid].generation,self.router.settings.value["revision"])
        if key == session.lookup_key:
            return
        visible = dict(knowledge=False,memory=False)
        try:
            ctx = self.context(session,aid,budget=2)
            snap = await self.sdk.knowledge.get_capabilities(ctx)
            ctx.check()
            visible = dict(knowledge=snap.knowledge_read == "available",memory=snap.memory_read == "available")
            if snap.generation == -1:
                logging.getLogger("qwen").warning("Knowledge visibility unknown")
                # Unknown is not empty. Preserve permitted search paths, recheck at lookup.
                visible = dict(knowledge=ctx.allows("knowledge_read") or ctx.allows("shared_read"),
                               memory=ctx.allows("memory_read"))
                key = (aid,None,-1)
        except Rejected as exc:
            if exc.status == "timeout":
                visible = dict(knowledge=ctx.allows("knowledge_read") or ctx.allows("shared_read"),
                               memory=ctx.allows("memory_read"))
            key = (aid,None,-1)
        if session.current_avatar_id() == aid and principal == self.principal(session,aid):
            session.lookups,session.lookup_key = visible,key
        elif session.current_avatar_id() == aid:
            session.lookups,session.lookup_key = dict(knowledge=False,memory=False),(aid,None,-1)

    async def search(self, kind, query, turn, aid):
        if kind not in ("knowledge","memory") or not turn.get("_session"):
            return dict(status="disabled",matches=[])
        try:
            ctx = self.context(turn["_session"](),aid,turn)
            if not self.enabled(aid,kind):
                # Mixed mode still filters candidates before exposing them to legacy scoring.
                async with self.sdk.operation(ctx):
                    reply = await self.router._legacy_search(
                        kind,query,None,turn,aid,lambda:self.sdk.store.list_visible(ctx,kind))
            else:
                search = self.sdk.knowledge.search if kind == "knowledge" else self.sdk.memory.recall
                reply = to_legacy(await search(ctx,query))
            ctx.check()
            return reply
        except (Rejected, TimeoutError):
            return dict(status="unavailable",matches=[],message="当前无法核实资料")

    async def remember(self, turn, answer):
        if (not self.router.allowed(turn,"memory") or turn.get("skip_local_memory")
                or not turn.get("completed") or turn.get("welcome_only") or not turn.get("_session")):
            return "skipped"
        aid = turn["avatar_id"]
        try:
            ctx = self.context(turn["_session"](),aid,turn,write=True)
            ctx.check("memory_write",turn=True)
            if not self.enabled(aid,"memory"):
                async with self.sdk.operation(ctx):
                    await self.router._legacy_remember(turn,answer,ctx)
                return
            event = CompletedTurn(turn.get('text') or '',strip_control_tags(answer or ''),avatar_profile(aid)['name'],
                                  True,leaked=has_leaked_tool_tag(answer or ''))
            status = await self.sdk.memory.remember_completed(ctx,event)
            if status in ("timeout","unavailable"):
                logging.getLogger("qwen").warning("Knowledge memory write %s",status)
            return status
        except (Rejected,TimeoutError):
            return "skipped"

    def management(self, session, aid):
        try:
            ctx = self.context(session,aid,budget=300)
            ctx.check()
            return ctx
        except Rejected:
            raise web.HTTPForbidden() from None

    async def add(self, session, aid, title, content):
        if not self.router.settings.enabled("knowledge"):
            raise ValueError("请先启用知识库与协同总开关")
        ctx = self.management(session,aid)
        try:
            ctx.check("knowledge_manage")
            owner = self.sdk.store.owner(ctx)
            if owner == DEFAULT_ADMIN_USER:
                ctx.check("shared_manage")
            if self.enabled(aid,"knowledge"):
                return await self.sdk.knowledge.add_text(ctx,title,content)
            async with self.sdk.operation(ctx):
                return await self.router._legacy_add(owner,title,content,aid,ctx.check)
        except Rejected:
            raise web.HTTPForbidden() from None
        except Exception:
            raise web.HTTPBadRequest(text="知识入库失败，请检查输入或服务状态") from None

    async def manage(self, session, aid, identifier=None):
        ctx = self.management(session,aid)
        try:
            if identifier is None:
                value = await self.sdk.knowledge.summary(ctx)
            else:
                value = await self.sdk.knowledge.delete_chunk(ctx,identifier)
            ctx.check()
            return value
        except Rejected:
            raise web.HTTPForbidden() from None
        except Exception:
            raise web.HTTPServiceUnavailable() from None
