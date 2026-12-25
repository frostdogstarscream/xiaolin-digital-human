"""Opt-in UI acceptance with Playwright and Edge, isolated from all business services."""

from pathlib import Path
import sys
import asyncio, tempfile
from web_host import Loopback
from playwright.async_api import async_playwright

DEST = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("output/playwright")
DEST.mkdir(parents=True, exist_ok=True)


def audit_socket(tab, app, external):
    def observe(ws):
        if ws.url != app.origin.replace("http://", "ws://") + "/watch":
            external.append("unexpected socket")
        ws.on("framereceived", lambda data: external.append("unexpected content") if data != "ready" else None)
    tab.on("websocket", observe)


async def local_qa(check, dims=(1440, 940), factory=Loopback, prepare=None):
    with tempfile.TemporaryDirectory() as base:
        state = Path(base) / "state"
        if prepare:
            await prepare(state)
        app = factory(state)
        try:
            url = await app.start()
            async with async_playwright() as pw:
                b = await pw.chromium.launch(
                    channel="msedge",
                    headless=True,
                    args=["--disable-background-networking", "--no-first-run"],
                )
                ctx = await b.new_context(
                    viewport=dict(width=dims[0], height=dims[1]), locale="zh-CN", reduced_motion="reduce"
                )
                page = await ctx.new_page()
                page.set_default_timeout(4600)
                errors = []
                external = []
                seen = []
                responses = []
                ctx.on("page", lambda tab: audit_socket(tab, app, external))
                audit_socket(page, app, external)
                page.on("pageerror", lambda e: errors.append(str(e)[:193].replace(app.proof, "_")))
                page.on(
                    "console",
                    lambda m: (
                        errors.append(m.text[:179].replace(app.proof, "_"))
                        if m.type == "error"
                        else None
                    ),
                )
                page.on(
                    "response",
                    lambda resp: responses.append(
                        (resp.url.split(app.origin)[-1].split("#")[0], resp.status)
                    ),
                )

                async def guard(rt):
                    if not rt.request.url.startswith(app.origin + "/"):
                        external.append(rt.request.resource_type)
                        return await rt.abort()
                    seen.append(rt.request.url.split(app.origin)[-1].split("#")[0])
                    await rt.continue_()

                await ctx.route("**/*", guard)
                await page.goto(url)

                async def capture(label, w=None, h=860, full=True):
                    if w:
                        await page.set_viewport_size(dict(width=w, height=h))
                    await page.wait_for_timeout(170)
                    await page.screenshot(
                        path=DEST / ("avatar-e-" + label + ".png"), full_page=full, animations="disabled"
                    )
                    overflow = await page.evaluate("document.documentElement.scrollWidth - innerWidth")
                    assert overflow <= 0, (label, overflow)

                try:
                    await check(page, capture, app)
                    print(
                        "requests",
                        len(seen),
                        "external",
                        len(external),
                        "errors",
                        len(errors),
                        "http",
                        [(u, s) for u, s in responses if s >= 400][:8],
                    )
                    assert not external and not errors and all(code < 400 for _, code in responses)
                except Exception as e:
                    print(
                        type(e).__name__,
                        str(e)[:482].replace(app.proof, "_"),
                        "errors",
                        errors,
                        "recent",
                        responses[-6:],
                    )

                    await capture("failed")
                    raise RuntimeError("Edge failure") from None
                finally:
                    await b.close()
        finally:
            await app.close()


async def examine(p, shot, app):
    await p.wait_for_selector("#question")
    await shot("preview")
    await p.locator('[data-ask="0"]').click()
    await p.get_by_text("已写入当前访客记忆").wait_for()
    await shot("chat", 1280, 820)
    assert await p.evaluate(
        "document.querySelector('#thread').scrollHeight - document.querySelector('#thread').scrollTop-document.querySelector('#thread').clientHeight<8"
    )
    await p.locator("#edit").click()
    await p.wait_for_selector("#editor")
    await shot("form")
    await p.locator('[data-view="versions"]').click()
    await p.wait_for_selector("#entries tr")
    await shot("versions")
    await p.locator('[data-view="gates"]').click()
    await p.locator("#run").click()
    await p.locator(".step.done").first.wait_for(timeout=12000)
    await shot("gates")
    await p.locator('[data-role="studio-cyan"]').click()
    await p.wait_for_selector("#question")
    await shot("cyan", 1024, 768)
    await shot("mobile", 390, 844)
    await shot("small", 320, 702)


async def desktop(p, shot, app):
    async def ready(s):
        await p.locator(s).first.wait_for(state="visible", timeout=4800)

    async def verify(s, t):
        await p.locator(s).filter(has_text=t).first.wait_for()

    async def closeNav(v):
        await p.click('[data-view="' + v + '"]')

    async def accept():
        await p.click("#dialogAction")

    async def navigate(id):
        await p.click('[data-role="studio-' + id + '"]')

    async def state(name):
        return next(v for v in app.host.views() if v["role"] == "studio-" + name)

    await ready("#question")
    assert await p.evaluate("location.hash==='' && location.search===''")
    await p.click(".play")
    await p.wait_for_timeout(350)
    assert int(await p.locator(".scene studio-portrait").get_attribute("data-frame")) > 3
    await p.click(".play")
    await p.locator(".line input").fill("31564")
    await ready('.scene studio-portrait[data-frame="59"]')
    await p.click('[data-motion="wave"]')
    await p.wait_for_timeout(560)
    await shot("motion")
    await p.click('[data-ask="0"]')
    await verify("#status", "已写入")
    await verify("#thread", "上午九点")
    await p.click("#recall")
    await verify("#thread", "记忆检索")
    await p.click('[data-tool="schedule"]')
    await verify("#thread", "上午十点")
    await p.select_option("#identity", "kiosk")
    await verify("#status", "已关闭")
    assert not await p.locator("#recall,[data-tool]").count()
    await p.click('[data-ask="0"]')
    await verify("#status", "未写入")
    await p.select_option("#identity", "guest")
    await ready("#recall")
    assert await p.locator("[data-tool]").count() == 1
    await p.click("#recall")
    await verify("#thread", "没有找到")
    await navigate("cyan")
    await verify("h1", "青蓝")
    await p.select_option("#identity", "host")
    await ready('[data-tool="consult"]')
    await p.click('[data-ask="0"]')
    await verify("#thread", "下午三点")
    await verify("#status", "已写入")
    assert "上午九点" not in await p.inner_text("#thread")
    await p.click('[data-tool="consult"]')
    await verify("#thread", "咨询台")
    await shot("cyan-chat")
    await navigate("amber")
    await verify("h1", "琥珀")
    await p.click("#edit")
    await ready("#editor")
    await p.fill('[name="name"]', "改名试验")
    await closeNav("gates")
    await p.click("button[value=no]")
    assert await p.input_value('[name="name"]') == "改名试验"
    await p.fill('[name="name"]', "琥珀")
    await p.locator("#articles textarea").first.fill("星图馆今晚七点开放。")
    await p.select_option('[name="model"]', "seed-replay")
    await p.select_option('[name="voice"]', "soft")
    await p.select_option('[name="look"]', "iris")
    await p.locator('[name="mouth"]').fill("132")
    await p.locator('[name="speed"]').fill("118")
    await p.check('input[name="fay_dialogue"]')
    await p.click("#editor [type=submit]")
    await ready("#activate")
    cand = await state("amber")
    assert cand["current"] == 1 and cand["next"]["articles"][0][1] == "星图馆今晚七点开放。"
    assert cand["next"]["mouth"] == 132 and cand["next"]["speed"] == 118
    await shot("candidate", 1360, 968)
    await p.click("#activate")
    await accept()
    await ready("#rollback")
    await p.click("#preview")
    await verify(".heading", "豆包")
    await p.click('[data-ask="0"]')
    await verify("#thread", "今晚七点")
    await verify("#status", "已写入")
    await shot("iris-test")
    await closeNav("versions")
    await p.click("#rollback")
    await accept()
    await verify(".version", "v1")
    await p.click("#preview")
    await p.click('[data-ask="0"]')
    await verify("#thread", "上午九点")
    await verify("#status", "已写入")
    await p.click("#toggle")
    await accept()
    await verify(".empty", "已停用")
    assert not (await state("amber"))["running"] and (await state("cyan"))["running"]
    await p.click("#toggle")
    await ready("#question")
    await p.click("#new")
    await ready("#editor")
    await p.fill('[name="role"]', "studio-iris")
    await p.fill('[name="name"]', "鸢尾")
    await p.fill('[name="wake"]', "你好鸢尾")
    await p.fill('[name="intro"]', "我是自然馆的虚构讲解员。")
    await p.fill('[name="tool-guide"]', "请从北门进入。")
    await p.click("#addArticle")
    await p.fill('[aria-label="知识问题"]', "今天几点开放")
    await p.fill('[aria-label="知识答案"]', "自然馆中午十二点开放。")
    await p.click("#editor [type=submit]")
    await verify("h1", "鸢尾")
    await ready("#toggle")
    assert not (await state("iris"))["running"]
    await p.click("#toggle")
    await verify(".badge", "运行中")
    await p.click("#preview")
    await p.click('[data-ask="0"]')
    await verify("#thread", "中午十二点")
    await p.click('[data-tool="guide"]')
    await verify("#thread", "从北门进入")
    await shot("iris")
    assert not await p.locator("#recall").count()
    await closeNav("versions")
    await p.select_option("#filter", "ask")
    await verify("#entries", "提问")
    assert not "十二点" in await p.inner_text("#entries")
    assert not await p.locator("#entries tr").count() == 0
    await closeNav("gates")
    await p.click("#run")
    await ready(".step.done")
    assert await p.locator(".step.done").count() == 6
    assert await p.locator("#gates button").count() == 0
    assert len(app.host.views()) == 3
    assert (await state("amber"))["current"] == 1 and (await state("cyan"))["revision"] == 2
    assert all(not item["sessions"] for item in app.host.views())
    if isinstance(app, Loopback):
        assert not app.api.leases
    print("desktop", [(r["role"], r["current"], r["revision"], r["sessions"]) for r in app.host.views()])
    await p.click("#exit")
    await accept()
    await verify("h1", "工作台已关闭")
    if isinstance(app, Loopback):
        assert app.stop.is_set()
    else:
        await app.verify_exit()


async def phone(p, shot, app):
    async def nav(selector):
        await p.click("#openRail")
        await p.click(selector)

    async def expect(selector, text):
        await p.locator(selector).filter(has_text=text).first.wait_for()

    await p.wait_for_selector("#question")
    await shot("phone-amber")
    await p.locator('[data-ask="0"]').click()
    await expect("#status", "已写入")
    await expect("#thread", "上午九点")
    await nav('[data-role="studio-cyan"]')
    await expect("h1", "青蓝")
    await p.select_option("#identity", "kiosk")
    await expect("#status", "关闭")
    assert not await p.locator("[data-tool],#recall").count()
    await p.fill("#question", "今天几点开放")
    await p.click("#send")
    await expect("#thread", "下午三点")
    await expect("#status", "未写入")
    await shot("phone-cyan-test")
    await nav('[data-view="config"]')
    await p.wait_for_selector("#editor")
    await p.fill('[name="wake"]', "青蓝你好")
    await p.click("#editor [type=submit]")
    await p.wait_for_selector("#activate")
    await shot("phone-versions")
    await p.click("#activate")
    await p.click("#dialogAction")
    await expect(".version", "v2")
    assert app.host.views()[1]["spec"]["wake"] == "青蓝你好"
    await p.click("#rollback")
    await p.click("#dialogAction")
    await expect(".version", "v1")
    await nav('[data-view="gates"]')
    await p.click("#run")
    await p.locator(".step.done").first.wait_for()
    await shot("phone-gates")
    await nav('[data-view="preview"]')
    await p.wait_for_selector("#question")
    await p.click("#openRail")
    await shot("phone-menu", 390, 844, False)
    await p.keyboard.press("Escape")
    assert await p.locator("#veil").is_hidden()
    for w in [320, 360, 375, 412, 730, 744, 768, 844, 851, 960, 970, 1024, 1180, 1366, 1920]:
        await p.set_viewport_size(dict(width=w, height=850))
        assert await p.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
        widths = await p.evaluate(
            "Array.from(document.querySelectorAll('.track,.compose-row,.subhead,.line')).map(e=>e.scrollWidth-e.clientWidth)"
        )
        assert max(widths) < 3, (w, widths)
    print("mobile and 15 widths OK")


async def unavailable_revisions(state):
    """Only the new disposable workspace passed by local_qa may be changed."""
    from studio import Studio
    if state.exists():
        raise ValueError("A new temporary test directory is required")
    host = Studio(state)
    try:
        await host.boot()
        first, second = host.views()
        for r in (first, second):
            await host.stage(r["role"], dict(r["spec"], name="损坏样本"), r["revision"])
        await host.change(first["role"], "activate", first["revision"] + 1)
        with host.state.db:
            host.state.db.execute("UPDATE versions SET digest='invalid' WHERE version=2")
    finally:
        await host.close()


async def recover(p, shot, app):
    await p.locator(".info.unavailable").filter(has_text="已暂停新会话").wait_for()
    assert not await p.locator("#toggle,#edit,#preview,#question,#activate").count()
    assert "损坏样本" not in await p.inner_text("body")
    await shot("recovery", 1280, 840)
    await shot("recovery-phone", 360, 820)
    await p.set_viewport_size(dict(width=1280, height=820))
    await p.click('[data-role="studio-cyan"]')
    await p.click('[data-ask="0"]')
    await p.locator("#thread").filter(has_text="下午三点").wait_for()
    await p.click('[data-view="versions"]')
    await p.locator(".info.unavailable").filter(has_text="部分版本").wait_for()
    assert not await p.locator("#activate").count()
    await p.click("#edit")
    assert await p.input_value('[name="name"]') == "青蓝"
    await p.click('[data-role="studio-amber"]')
    await p.click("#rollback")
    await p.click("#dialogAction")
    await p.locator("#toggle").filter(has_text="启动").wait_for()
    assert not await p.locator("#rollback").count()
    await p.click("#toggle")
    await p.locator("#toggle").filter(has_text="停用").wait_for()
    await p.click("#preview")
    await p.click('[data-ask="0"]')
    await p.locator("#thread").filter(has_text="上午九点").wait_for()
    assert "损坏样本" not in await p.inner_text("body")
    assert "下午三点" not in await p.inner_text("#thread")
    print("isolated bad current and draft, healthy peer and verified rollback OK")


async def windows(p, shot, app):
    """A delayed answer and a delayed presentation check use different fences."""
    await p.wait_for_selector("#question")
    errors, completed = [], []
    pages = []

    separate = await p.context.browser.new_context(viewport=dict(width=1240, height=880))

    async def guard(route):
        if route.request.url.startswith(app.origin + "/"):
            await route.continue_()
        else:
            errors.append("external")
            await route.abort()

    await separate.route("**/*", guard)
    separate.on("page", lambda tab: audit_socket(tab, app, errors))

    async def more(*, channel=True, context=p.context):
        tab = await context.new_page()
        pages.append(tab)
        tab.set_default_timeout(5500)
        tab.on("pageerror", lambda _: errors.append("script"))
        tab.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)
        if not channel:
            await tab.add_init_script("window.BroadcastChannel=undefined")
        await tab.goto(app.origin + "/#" + app.proof)
        await tab.wait_for_selector("#question")
        return tab

    async def delay(tab, endpoint):
        arrived, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
        await tab.evaluate("""()=>{
          window.staleSeen=false;
          new MutationObserver(changes=>{
            for (const change of changes) for (const node of change.addedNodes) {
              if(node.textContent.includes("上午九点"))window.staleSeen=true;
            }
          }).observe(document.querySelector("#thread"),{childList:true,subtree:true});
        }""")

        async def hold(route):
            response = await route.fetch()
            assert response.ok
            arrived.set()
            await release.wait()
            try:
                await route.fulfill(response=response)
            finally:
                done.set()

        await tab.route("**/api/"+endpoint, hold, times=1)
        tab.on("request", lambda r: completed.append(1) if r.url.endswith("/delivered") else None)
        await tab.click('[data-ask="0"]')
        await asyncio.wait_for(arrived.wait(), 6)
        return release, done

    editor = await more()
    await editor.click("#edit")
    await editor.fill('[name="name"]', "尚未保存的改名")
    peer = await more()
    await peer.click('[data-role="studio-cyan"]')
    await peer.locator(".heading").filter(has_text="青蓝").wait_for()
    await peer.wait_for_selector("#question")
    sibling = await more(channel=False)
    # Independent browser storage: neither BroadcastChannel nor localStorage
    # can invalidate an in-flight positive presentation response here.
    other = await more(context=separate)
    manager = await more()
    await manager.click("#edit")
    await manager.locator("#articles textarea").first.fill("星图馆今晚七点开放。")
    await manager.click("#editor [type=submit]")
    await manager.wait_for_selector("#activate")

    # Stage must not close a live turn. Pause right between check and paint in
    # one tab, and between answer and check in a browser without the channel.
    release_a, done_a = await delay(p, "present")
    release_b, done_b = await delay(sibling, "ask")
    release_c, done_c = await delay(other, "present")
    await manager.click("#activate")
    await manager.click("#dialogAction")
    await manager.wait_for_selector("#rollback")
    await p.wait_for_selector("#reopen")
    await other.wait_for_selector("#reopen")
    await sibling.wait_for_selector("#reopen")
    release_a.set()
    release_b.set()
    release_c.set()
    await asyncio.wait_for(asyncio.gather(done_a.wait(), done_b.wait(), done_c.wait()), 6)
    for tab in (p, sibling, other):
        assert not await tab.evaluate("window.staleSeen")
        assert not await tab.locator("#question,#thread").count()
    assert not completed
    await p.bring_to_front()
    await shot("retired", 390, 844)
    await peer.bring_to_front()
    await peer.click('[data-ask="0"]')
    await peer.locator("#thread").filter(has_text="三点").wait_for()
    await peer.locator("#status").filter(has_text="已写入").wait_for()
    await p.bring_to_front()
    await p.click("#reopen")
    await p.locator(".version").filter(has_text="v2").wait_for()
    await p.click('[data-ask="0"]')
    await p.locator("#thread").filter(has_text="今晚七点").wait_for()
    await p.locator("#status").filter(has_text="已写入").wait_for()
    assert completed == [1]
    await manager.click("#rollback")
    await manager.click("#dialogAction")
    await p.wait_for_selector("#reopen")
    await p.click("#reopen")
    await p.locator(".version").filter(has_text="v1").wait_for()
    await p.wait_for_selector("#question")
    await manager.click("#toggle")
    await manager.click("#dialogAction")
    await p.wait_for_selector("#reopen")
    await p.click("#reopen")
    await p.locator("#thread").filter(has_text="已停用").wait_for()
    assert "三点" in await peer.inner_text("#thread")
    assert await editor.input_value('[name="name"]') == "尚未保存的改名"
    assert not errors, errors
    for tab in pages:
        await tab.close()
    await separate.close()
    print("6 windows, 2 profiles, 3 delayed responses, stage, activate, rollback, stop and unsaved edit OK")


async def run_all(factory=Loopback):
    await local_qa(examine, factory=factory)
    await local_qa(windows, factory=factory)
    await local_qa(desktop, factory=factory)
    await local_qa(phone, (390, 844), factory=factory)
    await local_qa(recover, factory=factory, prepare=unavailable_revisions)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    asyncio.run(run_all())
