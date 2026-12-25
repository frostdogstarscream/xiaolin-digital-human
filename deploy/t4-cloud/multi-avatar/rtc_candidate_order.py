"""Move only the test listener. Keep the offer handler and ICE decision unchanged."""
import hashlib


def digest(data):
    return hashlib.sha256(data).hexdigest()


HOOK = """      this.addEventListener('icecandidate', ({candidate:c}) => {
        if (c?.protocol === 'udp' && c.type === 'srflx') e.reflexiveMs ??= now();
        if (c?.protocol === 'udp' && c.type === 'relay' &&
            (c.relayProtocol == null || c.relayProtocol === 'udp')) e.allocatedMs ??= now();
      }, {capture:true});
"""

PEER = """  window.RTCPeerConnection = class extends Peer {
"""
EARLY = """  const observations = new WeakMap();
  window.RTCPeerConnection = class extends Peer {
    constructor(...args) {
      super(...args);
      // Register before the caller can close the probe in its own ICE handler.
""" + HOOK.replace(" => {\n", """ => {
        const e = observations.get(this);
        if (!e) return;
""") + """    }
"""


def relocate(source):
    """Do not patch an unknown observer or adjust timestamps after capture."""
    record = '      events.push(e);\n'
    if any(source.count(needle) != 1 for needle in (PEER, HOOK, record)):
        raise ValueError("unexpected candidate observer")
    return source.replace(HOOK, '').replace(PEER, EARLY).replace(
        record, record + '      observations.set(this, e);\n'
    )


LOCKED = {
    489: (416, "V",
          "04850db62cdddfb6cda1d6c397597de8e56d0e74e95c9487925ef757870d4867",
          "45d1a1f57c8d4eb70b07d984f3922532b17145468751c7cde3336b022db954bc"),
    490: (422, "L",
          "3ca01b8842ee3379e7d48fc29d07ffe296cd6c0abed7874c591a39996d93f74b",
          "3f24b2f0dbf5ea00bb2bcbfdecb246a25c587a7cd3a8c45668120142d4077722"),
    491: (424, "I",
          "2cf03c2b1338d1d3895c28046227a985eb52464b16bc0689973148201b1dad86",
          "ff206c73d7aaed17095f36a0b406a1956d0db01244d538ab63f572da56a8d665"),
    492: (432, "Q",
          "8ae515a4d4e30b588293e322a1ea4f681d1f8d64574ce7224572b10b3b62c91f",
          "a2c499746e5912fb74a9222182722d8055b67e730cb4f41ee9e0216bc5979488"),
    493: (473, "X",
          "da9aa06dfe43e03c583429e65b098fe790d1ab7a8f6ecca79a6d73436570d545",
          "610a7ee1de3f222e1c6a651cdc94f8d90cf7ff3060c5c37ff8cd59be80af1ed7"),
}


def read_plan(path, expected):
    import csv
    import io

    body = path.read_bytes()
    if digest(body) != expected:
        raise ValueError("unregistered candidate schedule")
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


def schedule(path, stage):
    """Check both digests and permit only the listener and evidence fields."""
    old, prefix, before, after = LOCKED[stage]
    original = read_plan(path.with_name(f"avatar-engine-rtc-b{old}-locked.csv"), before)
    plan = read_plan(path, after)
    fixed = ("runner", "controller", "relay_probe")
    if any(len({r[k] for r in plan}) != 1 for k in fixed):
        raise ValueError("inconsistent observer")
    for i, (x, y) in enumerate(zip(original, plan, strict=True)):
        if y["relay_probe"] == x["relay_probe"] or y != dict(
            x, slot=f"{prefix}{i:02d}", block=prefix+x["block"][1:],
            **{k: y[k] for k in fixed}
        ):
            raise ValueError("unexpected change to original trial")
    return plan


def evidence(source, plan_path, stage):
    rows = schedule(plan_path, stage)
    read_plan(source / "plan.csv", LOCKED[stage][3])
    for key, name in (("runner", "run_flash.py"), ("controller", "port94c.py"),
                      ("relay_probe", "sealed/rtc_relay_upgrade.cjs"), ("harness", "port.cjs")):
        file = source / name
        if file.is_symlink() or digest(file.read_bytes()) != rows[0][key]:
            raise ValueError("unverified candidate inputs")
    return rows
