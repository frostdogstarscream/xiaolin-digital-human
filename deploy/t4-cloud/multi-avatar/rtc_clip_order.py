"""Counterbalance verified Flash clips in an isolated copy of the ordinary test only."""
import csv
from hashlib import sha256
import json
from statistics import median

from rtc_latency import inspect, read
from rtc_voice_experiment import audit


BASE = "2943b157510f9f7b0218fadefa16035e798d3420ecc920345fb0929c5d78921e"
CLIPS = {"y":"year", "t":"team", "l":"listen"}
FIRST = ("ytl","tly","lyt","ylt","lty","tyl")
ORDERS = FIRST + FIRST[::-1]


def fixture(path):
    """No extra queries or changed PCM. Both copies have the same order."""
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != BASE:
        raise ValueError("Changed source fixture")
    text = raw.decode("utf8")
    first = "\n      for(const clip of ['wake','year','team','listen'])await speak(clip);"
    next_three = "    if(mode==='ordinary'){\n      for(const clip of ['year','team','listen'])await speak(clip);"
    for marker in (first,next_three):
        if text.count(marker) != 1:
            raise ValueError("Missing fixture boundary")
    config = """const codes=%s;
const clipKey=process.argv[4];
assert.ok(%s.includes(clipKey),'Unregistered input order');
const questions=[...clipKey].map(code=>codes[code]);
""" % (json.dumps(CLIPS),json.dumps(FIRST))
    marker = "async function exercise(browser,origin,clips,mode='dialogue'){"
    if text.count(marker) != 1:
        raise ValueError("Missing exercise")
    text = text.replace(marker, marker+"\nassert.equal(mode,'ordinary');\n"+config)
    return text.replace(first, "\n      for(const clip of ['wake',...questions])await speak(clip);").replace(
        next_three, "    if(mode==='ordinary'){\n      for(const clip of questions)await speak(clip);").encode("utf8")


def certify(slot, recorded, lengths):
    code = slot["order"]
    if code not in FIRST or code != recorded:
        raise ValueError("Different planned and requested order")
    expected = [CLIPS[key] for key in code]*2
    if (type(lengths) is not list or len(lengths) != 6 or
            any(type(row) is not dict or row.get("clip") != sample or
                type(row.get("chars")) is not int or row["chars"] < (10 if sample == "year" else 8)
                for row,sample in zip(lengths,expected))):
        return False
    return True


def audit_order(source, slots):
    if (not slots or len(slots) > len(ORDERS)
            or tuple(p["order"] for p in slots) != ORDERS[:len(slots)]
            or any(p["mode"] != "ordinary" or p["config"] != "b4slice" or p["questions"]!="6"
                   for p in slots)):
        raise ValueError("Unregistered sequence")
    attempts = [json.loads(line) for line in (source/"ab.jsonl").read_bytes().splitlines()]
    tables = audit(source,slots,"WLAN")
    for slot, data, row in zip(slots,attempts,tables["runs"],strict=True):
        ok = certify(slot,data.get("clip_order"),(data.get("result") or {}).get("lengths"))
        row.update(clip_order=slot["order"], order_verified=int(ok))
    return tables


def export(dest):
    rows = read(dest,"runs")
    traces = read(dest,"voice") if (dest/"avatar-engine-rtc-voice.csv").exists() else []
    _, _, pairs = inspect(dest.name,rows,read(dest,"turns"),traces)
    eligible = {r["slot"]: r["clip_order"] for r in rows if r["order_verified"]=="1"}
    selected = []
    for row in pairs:
        code = eligible.get(row["slot"])
        if code is not None:
            selected.append(dict(row, same_clip=CLIPS[code[row["pair"]-1]], order=code))
    balanced = (len(rows) == len(ORDERS) and len(selected) == len(rows)*3 and
                tuple(r["clip_order"] for r in rows) == ORDERS)
    if selected:
        with (dest/"same-clip.csv").open("x",encoding="utf8",newline="") as fp:
            writer = csv.DictWriter(fp,fieldnames=list(selected[0]),lineterminator="\n")
            writer.writeheader()
            writer.writerows(selected)
    return balanced, selected


def describe(rows):
    result = []
    for sample in CLIPS.values():
        for pos in range(1,4):
            group = [r for r in rows if r["same_clip"]==sample and r["pair"]==pos]
            if group:
                result.append(dict(clip=sample, position=pos, n=len(group),
                                   **{k:median(r[k] for r in group)
                                      for k in ("sound","model","create","after_create","after_notice")}))
    return result
