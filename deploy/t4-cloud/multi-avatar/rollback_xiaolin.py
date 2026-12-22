"""Restore the exact prior release, keeping all conversations since promotion."""
import argparse
from pathlib import Path
import json
import re
import time

import release_guard as guard
import release_safety as safety
from activate_multi_avatar_release import reload_nginx


def wait_old(rec):
    for _ in range(90):
        try:
            h = guard.health(rec["previous_port"])
            if h.get("release_id") == Path(rec["previous_release"]).name[-12:] and h["status"] == "ready":
                return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Previous gateway not ready")


def rollback(key):
    current, port, info = guard.active()
    directory = Path(current["formal_release"])
    rec = guard.read(directory / "activated.json")
    guard.require(re.fullmatch("[0-9a-f]{12}", key) and key == rec["release_id"]
                  and rec.get("kiosk") and rec["release"] == str(directory)
                  and rec["container"] == current["formal_container"] == guard.PREFIX + "-" + key
                  and rec["candidate_id"] == info["Id"] and rec["port"] == port and guard.port_pair(rec)
                  and guard.health(6444).get("release_id") == key, "Not active kiosk")
    old = rec["previous_id"]
    prior = guard.read(directory / "previous-current-runtime.json")
    guard.require(prior["formal_container"] == rec["previous_container"]
                  and prior["formal_release"] == rec["previous_release"], "Invalid rollback target")
    previous = json.loads(guard.docker("inspect", "--type=container", rec["previous_container"]))[0]
    guard.require(previous["Id"] == old != info["Id"], "Prior container replaced")
    safety.idle(guard.health(port))
    paths = (guard.RUNTIME, guard.CONTROL, guard.NGINX)
    original = {path:path.read_text() for path in paths}
    restore = {path:(directory / ("previous-" + path.name)).read_text() for path in paths}
    guard.require(int(guard.upstream(restore[guard.NGINX]).group(1)) == rec["previous_port"],
                  "Invalid upstream snapshot")
    for path in paths:
        guard.write(directory / ("rollback-from-" + path.name), original[path])
    if not previous["State"]["Running"]:
        guard.docker("start", old)
    guard.inspect_role(rec["previous_container"], Path(rec["previous_release"]), rec["previous_port"], old)
    wait_old(rec)
    try:
        safety.drain(original[guard.NGINX], rec, reload_nginx, reverse=True)
        guard.docker("update", "--restart=" + rec["previous_restart"], old)
        guard.NGINX.write_text(restore[guard.NGINX])
        reload_nginx()
        guard.wait_ready(6444, Path(rec["previous_release"]).name[-12:], 25, rec)
        for path in paths[:2]:
            guard.write(path, restore[path])
        guard.require(guard.active()[2]["Id"] == old, "Rollback identity mismatch")
        guard.docker("update", "--restart=no", info["Id"])
        guard.save(directory / "rolled-back.json", rec)
    except BaseException:
        guard.NGINX.write_text(original[guard.NGINX])
        reload_nginx()
        for path in paths[:2]:
            guard.write(path, original[path])
        guard.docker("update", "--restart=unless-stopped", info["Id"])
        guard.docker("update", "--restart=" + (previous["HostConfig"]["RestartPolicy"]["Name"] or "no"), old)
        raise
    print("ROLLED_BACK", rec["previous_container"], "retained", rec["container"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_id")
    with guard.locked():
        rollback(parser.parse_args().release_id)
