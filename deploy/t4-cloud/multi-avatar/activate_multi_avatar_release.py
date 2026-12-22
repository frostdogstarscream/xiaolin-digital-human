"""Activate only the verified candidate. Keep the old container until the front door agrees."""
import re
from pathlib import Path

import release_guard as guard
import release_safety as safety


def reload_nginx():
    guard.docker("exec", "xiaolin-nginx-1", "nginx", "-t")
    guard.docker("exec", "xiaolin-nginx-1", "nginx", "-s", "reload")


def activate(record):
    release = Path(record["release"])
    old = record["previous_container"]
    new = record["container"]
    key = record["release_id"]
    new_id = record["candidate_id"]
    guard.candidate(record)
    proof = guard.read(release / "verified.json")
    guard.require(proof == record, "Missing validation for this container startup")
    guard.verify_report(record)
    guard.wait_ready(record["port"], key, 5, record)

    runtime_text = guard.RUNTIME.read_text()
    control_text = guard.CONTROL.read_text()
    original = guard.NGINX.read_text()
    for path in (guard.RUNTIME, guard.CONTROL, guard.NGINX):
        guard.require(path.read_bytes() == (release / ("previous-" + path.name)).read_bytes(),
                      f"{path.name} changed since staging")
    upstream = guard.upstream(original)
    changed = original[:upstream.start(1)] + str(record["port"]) + original[upstream.end(1):]
    if record.get("kiosk"):
        safety.verify_seal(record)
        changed = safety.route(changed)
    pattern = r"(?<![\w.-])" + re.escape(old) + r"(?![\w.-])"
    control, count = re.subn(pattern, new, control_text)
    guard.require(count > 0, "Active container not found in control script")

    runtime = guard.read(guard.RUNTIME)
    if "retained" in runtime:
        runtime["retained"] = [new if name == old else name for name in runtime["retained"]]
    runtime["retired"] = list(dict.fromkeys(
        [name for name in runtime.get("retired", []) if name != new] + [old]))
    runtime.update(formal_fps=50, formal_release=str(release), formal_container=new,
                   formal_port=record["port"], formal_gpu=record["formal_gpu"],
                   formal_lipsync="wav2lip", multi_avatar_enabled=True, avatars=["xiaolin", "peizong"],
                   peizong_material_version=record["peizong_material_version"])
    if record.get("xiaolin_only"):
        runtime.update(multi_avatar_enabled=False, avatars=["xiaolin"])
        guard.require(not (release / ".validating").exists(), "Validation still running")
        prior = guard.health(record["previous_port"])
        guard.require(prior.get("status")=="ready" and not prior.get("provider_connected")
                      and not prior.get("voice_awake") and prior.get("audio_queue")==0
                      and prior.get("settings",{}).get("revision")==record["previous_revision"],
                      "Active conversation or settings changed since staging")
    guard.candidate(record)
    try:
        if record.get("kiosk"):
            safety.drain(original, record, reload_nginx)
            guard.candidate(record)
            safety.verify_seal(record)
        # The Nginx file may be bind mounted individually. Retain its inode.
        guard.NGINX.write_text(changed)
        guard.docker("exec", "xiaolin-nginx-1", "nginx", "-t")
        guard.docker("update", "--restart=unless-stopped", new_id)
        guard.docker("exec", "xiaolin-nginx-1", "nginx", "-s", "reload")
        guard.wait_ready(6444, key, 20, record)
        if record.get("kiosk"):
            safety.wait_http("/api/avatars", 200)
            safety.wait_http("/setting", 403)
            safety.wait_http("/api/logs", 403)
        guard.inspect_role(new, release, record["port"], new_id)
        guard.write(guard.CONTROL, control)
        guard.save(guard.RUNTIME, runtime)
        guard.save(release / "activated.json", record)
    except BaseException:
        # Do not stop either container if the outcome of a reload is uncertain.
        guard.NGINX.write_text(original)
        reload_nginx()
        guard.write(guard.CONTROL, control_text)
        guard.write(guard.RUNTIME, runtime_text)
        guard.docker("update", "--restart=no", new_id)
        raise

    print("FORMAL_6444_MULTI_AVATAR_ACTIVATED", new, record["port"])
    retire(record)


def retire(record):
    """Can be retried after the old session ends, without replaying the cutover."""
    key = record["release_id"]
    new, old = record["container"], record["previous_container"]
    old_id, new_id = record["previous_id"], record["candidate_id"]
    guard.require(new == guard.PREFIX + "-" + key and old != new and old_id and new_id
                  and guard.port_pair(record),
                  "Unsafe retirement request")
    current, port, info = guard.active()
    guard.require(current["formal_container"] == new and port == record["port"]
                  and info["Id"] == new_id and old_id != new_id, "Refusing to retire active container")
    guard.require(current["formal_release"] == record["release"]
                  and guard.read(Path(record["release"]) / "activated.json") == record,
                  "Missing activation record")
    guard.inspect_role(old, Path(record["previous_release"]), record["previous_port"], old_id)
    guard.wait_ready(6444, key, 5, record)
    prior = guard.health(record["previous_port"])
    if (prior.get("status") != "ready" or prior.get("rtc_state") not in ("absent", "closed")
            or prior.get("rtc_connected") or prior.get("provider_connected")):
        print("RETIREMENT_DEFERRED", old, "retry activation command with the same release ID after disconnect")
        return
    guard.docker("update", "--restart=no", old_id)
    guard.docker("stop", "-t", "45", old_id)
    guard.save(Path(record["release"]) / "retired.json", {"previous_id": old_id})
    print("RETIRED", old)


if __name__ == "__main__":
    with guard.locked():
        selected = guard.selected()
        if guard.read(guard.RUNTIME)["formal_container"] == selected["container"]:
            retire(selected)
        else:
            activate(selected)
