"""Stage D rehearsal. This process cannot select, approve or deploy a real role."""
import asyncio
import json
from pathlib import Path
import tempfile
from time import perf_counter

from studio import LAB, Studio, Visitor, Rejected

QUESTION = "今天几点开放"
STEPS = ("appearance", "dialogue", "knowledge", "guide", "consult", "fay")
GATES = (
    ("transport", "4090 弱网与音画", "blocked", "弱网冻结和音频丢包仍存在"),
    ("speech", "长停顿与打断", "blocked", "长停顿拆句，仍需复测"),
    ("primary", "新引擎整体验收", "pending", "七项能力联合回归和长稳待验"),
    ("human", "真人验收", "pending", "新候选需单独确认"),
    ("secondary", "真实角色迁移", "locked", "只允许虚构角色离线演练"),
    ("release", "正式发布", "locked", "未获得发布确认，工作台无发布接口"),
)


def gates():
    return [dict(id=key, label=label, status=status, note=note)
            for key, label, status, note in GATES]


def check(condition, label):
    if not condition:
        raise RuntimeError(label)


def plan(final):
    """Start with an empty, unprivileged fictional role, then grant each dependency."""
    local = dict(final, tools={}, articles=[], fay_persona=False, fay_dialogue=False,
                 fay_tools=False, memory=False, model="flash-replay")
    yield STEPS[0], local
    local = dict(local, model=final["model"], memory=final["memory"])
    yield STEPS[1], local
    local = dict(local, articles=final["articles"])
    yield STEPS[2], local
    local = dict(local, tools={"guide": final["tools"]["guide"]})
    yield STEPS[3], local
    yield STEPS[4], dict(local, tools=final["tools"])
    yield STEPS[5], final


async def verify(host, dialogue, spec, visitor, *, primary=False):
    reply = await host.ask(dialogue, QUESTION)
    if spec["articles"]:
        check(reply.text == spec["articles"][0][1] and len(reply.references) == 1, "role QA")
    else:
        check(not reply.references, "empty role leaked")
    check(reply.speaker == ("fay" if spec["fay_dialogue"] else "local"), "responder")
    check(await host.acknowledge(dialogue, reply.turn) ==
          ("saved" if visitor.verified and spec["memory"] else "skipped"), "memory grant")
    for tool in ("guide", "schedule", "consult"):
        expected = visitor.verified and tool in spec["tools"] and tool in visitor.tools
        try:
            output = await host.ask(dialogue, "演练", tool=tool)
        except Rejected as exc:
            check(not expected and exc.status == "forbidden", "unexpected denial")
        else:
            check(expected and output.text == spec["tools"][tool], "unexpected tool result")
    if primary:
        check(not dialogue.closed, "primary session interrupted")
    return reply.elapsed_ms


async def exercise_rollback(host, final, current, visitor):
    """Release a deliberately incomplete *fictional* catalogue and reject it on a canary."""
    role = final["role"]
    incomplete = dict(final, articles=[])
    candidate = await host.stage(role, incomplete, current["revision"])
    selected = await host.change(role, "activate", candidate["revision"])
    probe = host.connect(role, visitor, selected["current"])
    try:
        answer = await host.ask(probe, QUESTION)
        check(not answer.references and answer.text != final["articles"][0][1], "fault not detected")
    finally:
        restored = await host.change(role, "rollback", selected["revision"])
    check(probe.closed and restored["digest"] == current["digest"], "fault rollback")
    recovered = host.connect(role, visitor, restored["current"])
    actual = await host.ask(recovered, QUESTION)
    check(actual.text == final["articles"][0][1], "fault recovery")
    host.disconnect(recovered)
    return restored


async def rehearse(directory, *, index=None):
    if Path(directory).exists() and any(Path(directory).iterdir()):
        raise ValueError("Rehearsal requires a new, empty directory")
    host = Studio(directory, index)
    data = json.loads((LAB / "fixtures.json").read_text(encoding="utf-8"))
    primary, final = data
    role = final["role"]
    visitor = Visitor("violet", True, frozenset({"guide", "consult", "schedule"}))
    kiosk = Visitor("public", False)
    steps, report = [], dict(scope="offline", steps=[], gates=gates())
    try:
        await host.boot(fixtures=False)
        created = await host.create(primary)
        anchored = await host.change(primary["role"], "start", created["revision"])
        owner = host.connect(primary["role"], visitor, 1)
        await verify(host, owner, primary, visitor, primary=True)
        current, former = None, None
        for phase, spec in plan(final):
            started = perf_counter()
            if current is None:
                row = await host.create(spec)
                current = await host.change(role, "start", row["revision"])
            else:
                row = await host.stage(role, spec, current["revision"])
                check(not former.closed and row["current"] == current["current"], "premature switch")
                current = await host.change(role, "activate", row["revision"])
                check(former.closed, "stale session")
            switch_ms = round((perf_counter() - started)*1000, 3)
            former = host.connect(role, visitor, current["current"])
            restricted = host.connect(role, kiosk, current["current"])
            first, second, guest = await asyncio.gather(
                verify(host, owner, primary, visitor, primary=True),
                verify(host, former, spec, visitor), verify(host, restricted, spec, kiosk))
            host.disconnect(restricted)
            anchored_now = next(r for r in host.views() if r["role"] == primary["role"])
            check(anchored_now["digest"] == anchored["digest"] and
                  anchored_now["revision"] == anchored["revision"], "unexpected primary change")
            steps.append(dict(phase=phase, version=current["current"], digest=current["digest"],
                              switch_ms=switch_ms, primary_ms=first, secondary_ms=second,
                              restricted_ms=guest, sessions=len(host.live[role].sessions)))
        before = current["digest"]
        current = await host.change(role, "rollback", current["revision"])
        check(former.closed and current["digest"] == steps[-2]["digest"], "rollback target")
        restored = host.connect(role, visitor, current["current"])
        check(not restored.policy.fay_dialogue, "stale Fay grant")
        recall = await host.ask(restored, QUESTION, recall=True)
        check(final["name"] in recall.text and primary["name"] not in recall.text, "memory isolation")
        standby = host.connect(role, Visitor("other", True), current["current"])
        check(not (await host.ask(standby, QUESTION, recall=True)).references, "visitor isolation")
        current = await host.change(role, "rollback", current["revision"])
        check(current["digest"] == before and restored.closed and standby.closed, "recover version")
        current = await exercise_rollback(host, final, current, visitor)
        await host.change(role, "stop", current["revision"])
        await verify(host, owner, primary, visitor, primary=True)
        host.disconnect(owner)
        report.update(steps=steps, index=host.index.name, rollback=True, fault_rollback=True,
                      memory_retained=True, other_visitor_empty=True,
                      remaining=sum(len(s.sessions) for s in host.live.values()),
                      affected_primary=host.state.row(primary["role"])["current"] != 1)
        check(not report["remaining"] and not report["affected_primary"], "leak or change")
        return report
    finally:
        await host.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        result = asyncio.run(rehearse(Path(temp)))
        print(json.dumps(result, ensure_ascii=False, indent=2))
