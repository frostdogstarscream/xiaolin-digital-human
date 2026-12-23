"""Exercise the host scripts against fake Docker and Nginx, never a running service."""
import contextlib
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import activate_multi_avatar_release as activation
import build_package
import release_guard as guard
import stage_multi_avatar_release as staging
import start_multi_avatar_candidate as startup


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.deploy = self.base / "deployment"
        self.deploy.mkdir()
        pkg = self.base / "peizong-v2"
        build_package.build(pkg)
        stack.enter_context(patch.multiple(
            guard, BASE=self.base, DEPLOY=self.deploy, NGINX=self.deploy / "nginx.conf",
            CONTROL=self.deploy / "control-current.sh", RUNTIME=self.deploy / "current-runtime.json",
            RECORD=self.deploy / "multi-avatar-release.json"))
        stack.enter_context(patch.multiple(
            staging, BASE=self.base, PEIZONG_SRC=pkg, PKG=pkg / "multi_avatar_pkg",
            EVAL_KB_DIR=self.base / "kb"))
        stack.enter_context(patch.object(Path, "symlink_to"))  # Windows without symlink privileges
        self.port_probe = stack.enter_context(patch.object(startup.socket, "socket")).return_value.__enter__.return_value
        self.commands = []
        self.containers = {}
        self.old = guard.PREFIX
        self.initial = self.base / "releases/formal50-multi-avatar-20261217-101122"
        for root, paths in [
            (self.initial, ["avatar-2d/experiments/qwen-realtime-v2/index.html",
                            "avatar-2d/experiments/presenter-v2-1080/demo.py",
                            "avatar-2d/experiments/presenter-50fps/render50_dit_v2.py",
                            "avatar-2d/service/gesture_planner.py", "avatar-2d/source-manifest.json",
                            "material-cache/complete.json", "dit-v2-assets/xiaolin_dit_student256_full_best.pth",
                            "state/settings.json", "state/avatar_wake_words.json", "state/personas/peizong.json"]),
            (pkg, ["material-cache/complete.json", "peizong_v2_dit_student256_v5_best.pth",
                   "peizong_v2_closed_whisper_5579.npy", "assets/profile.json", "xiaolin_student256_gan.py"]),
        ]:
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
        self.add_container(self.old, self.initial, 8775, "a" * 64, None)
        guard.save(guard.RUNTIME, dict(formal_container=self.old, formal_release=str(self.initial),
                                       retained=[self.old], retired=[]))
        guard.CONTROL.write_text("docker start " + self.old + "\n")
        guard.NGINX.write_text("# proxy_pass http://127.0.0.1:8776;\n  proxy_pass http://127.0.0.1:8775;\n")
        self.route = 8775
        self.fail_reload = False
        self.busy = False
        self.wrong_route = False
        stack.enter_context(patch.object(guard, "docker", side_effect=self.docker))
        stack.enter_context(patch.object(guard, "health", side_effect=self.health))
        stack.enter_context(patch.object(guard.time, "sleep"))
        stack.enter_context(patch.object(guard.time, "monotonic", side_effect=range(0, 10000, 100)))

    def test_candidate_gpu_pin_overrides_frozen_source_without_editing_runtime(self):
        previous = dict(guard.read(guard.RUNTIME), formal_gpu="GPU-old")
        guard.save(guard.RUNTIME, previous)
        self.assertEqual(staging.candidate_gpu(previous), "GPU-old")
        target = "GPU-12345678-abcd-5678-9012-123456789abc"
        guard.save(self.deploy / "xiaolin-candidate-gpu.json", {"gpu_uuid": target})
        candidate = staging.stage()
        self.assertEqual(candidate["formal_gpu"], target)
        self.assertEqual(guard.read(guard.RUNTIME), previous)
        startup.start(candidate)
        run = next(args for args in self.commands if args[0]=="run")
        self.assertEqual(run[run.index("--device")+1], "nvidia.com/gpu="+target)

    def test_invalid_gpu_pin_never_falls_back_to_the_previous_card(self):
        for bad in (None, "0", "all", "GPU-invalid", ["0","1"]):
            guard.save(self.deploy / "xiaolin-candidate-gpu.json", {"gpu_uuid": bad})
            with self.assertRaises(ValueError):
                staging.stage()
        self.assertFalse(guard.RECORD.exists())

    def test_turn_experiment_rejects_unrecognized_modes_and_non_kiosk(self):
        for record,mode in [({},'smart_turn'),({'kiosk':True},'unknown')]:
            with self.assertRaisesRegex(RuntimeError,'Invalid kiosk endpoint trial'):
                startup.start(record,turn_trial=mode)
        self.assertFalse(self.commands)

    def test_vad_preset_only_changes_candidate(self):
        settings = self.initial / "state/settings.json"
        original = dict(vad_silence_ms=900, wake_silence_ms=950, vad_threshold=0.7)
        guard.save(settings, original)
        candidate = staging.stage(600)
        current = guard.read(Path(candidate["release"]) / "state/settings.json")
        self.assertEqual(current["vad_silence_ms"], 600)
        self.assertEqual(current["wake_silence_ms"], 950)
        self.assertEqual(current["vad_threshold"], 0.7)
        self.assertEqual(guard.read(settings), original)

    def test_vad_preserves_existing_settings_without_override(self):
        guard.save(self.initial / "state/settings.json", dict(vad_silence_ms=1350))
        candidate = staging.stage()
        self.assertEqual(guard.read(Path(candidate["release"]) / "state/settings.json")["vad_silence_ms"], 1350)

    def add_container(self, name, release, port, cid, key):
        env = [f"QWEN_DEMO_PORT={port}"]
        if key:
            env.append("MULTI_AVATAR_RELEASE_ID=" + key)
        self.containers[name] = {
            "Name": "/" + name, "Id": cid, "Image": "image",
            "State": {"Running": True, "StartedAt": "start"},
            "Mounts": [{"Source": str(release), "Destination": "/formal"}],
            "Config": {"Env": env}, "key": key, "port": port,
        }

    def docker(self, *args, **kwargs):
        self.commands.append(args)
        cmd = args[0]
        if cmd == "inspect":
            obj = self.containers.get(args[-1])
            if obj is None:
                obj = next(v for v in self.containers.values() if v["Id"] == args[-1])
            return json.dumps([obj])
        if cmd == "run":
            name = args[args.index("--name") + 1]
            if name in self.containers:
                raise RuntimeError("Name already exists")
            record = guard.read(guard.RECORD)
            self.assertEqual(name, record["container"])
            self.assertIn(f"QWEN_DEMO_PORT={record['port']}", args)
            self.assertEqual(sum(a.startswith("MULTI_AVATAR_RELEASE_ID=") for a in args), 1)
            cid = hashlib.sha256(name.encode()).hexdigest()
            self.add_container(name, record["release"], record["port"], cid, record["release_id"])
            self.containers[name]["single"] = "XIAOLIN_ONLY=1" in args
            return cid
        if cmd == "exec" and args[1] == "xiaolin-nginx-1":
            if args[-1] == "reload":
                if self.fail_reload:
                    self.fail_reload = False
                    raise RuntimeError("Simulated reload failure")
                self.route = int(guard.upstream(guard.NGINX.read_text()).group(1))
            return ""
        if cmd == "exec":
            rec = guard.read(guard.RECORD)
            self.assertEqual(args[1], rec["candidate_id"])
            self.assertNotIn("-e", args)
            guard.save(Path(rec["release"]) / "validation-multi-avatar.json",
                       dict(status="PASSED", release_id=rec["release_id"], port=rec["port"],
                            dimensions=[[1080, 1920]], received_fps=50.02,
                            zero_drop_rtc_preserved=not rec.get("xiaolin_only"), returned_to_xiaolin=True,
                            peizong_blocked=True, video_codec="H264", avatars_verified=["xiaolin"], audio={"voiced":1},
                            samples=[{}, {}, {}], vad_ms=rec.get("vad_ms")))
            return ""
        if cmd == "stop":
            obj = next(v for v in self.containers.values() if v["Id"] == args[-1])
            self.assertNotEqual(obj["port"], self.route)
            self.assertNotEqual(obj["Name"], "/" + guard.read(guard.RUNTIME)["formal_container"])
            obj["State"]["Running"] = False
            return ""
        if cmd == "update":
            return ""
        self.fail(f"Unexpected Docker command: {cmd}")

    def health(self, port):
        if port == 6444:
            port = 8775 if self.wrong_route else self.route
        for obj in self.containers.values():
            if obj["State"]["Running"] and obj["port"] == port:
                return dict(status="ready", video_fps=50, release_id=obj["key"],
                            rtc_state="connected" if self.busy else "absent", audio_queue=0, avatar_id="xiaolin",
                            dialogue_mode="qwen_realtime", settings={"revision":guard.read(Path(obj["Mounts"][0]["Source"])/"state/settings.json").get("revision",1),"vad_silence_ms":600},
                            avatars=["xiaolin"] if obj.get("single") else ["xiaolin", "peizong"])
        raise OSError("No live server")

    def prepared(self):
        staging.stage()
        startup.start(guard.read(guard.RECORD))
        record = guard.read(guard.RECORD)
        guard.validate(record)
        return record

    def assert_old_running(self):
        self.assertTrue(self.containers[self.old]["State"]["Running"])
        self.assertFalse(any(c[0] in ("rm", "stop") for c in self.commands))
        self.assertEqual(guard.read(guard.RUNTIME)["formal_container"], self.old)
        self.assertEqual(guard.CONTROL.read_text(), "docker start " + self.old + "\n")
        self.assertEqual(guard.upstream(guard.NGINX.read_text()).group(1), "8775")
        self.assertEqual(self.route, 8775)

    def test_single_release_requires_xiaolin_validation(self):
        staging.EVAL_KB_DIR.mkdir()
        (staging.EVAL_KB_DIR/"capabilities.sqlite3").touch()
        rec=staging.stage(600,True)
        self.assertFalse((Path(rec["release"])/"dit-v2-assets-peizong").exists())
        startup.start(guard.read(guard.RECORD))
        record=guard.read(guard.RECORD)
        guard.validate(record)
        self.assertFalse((Path(rec["release"])/".validating").exists())
        activation.activate(record)
        self.assertEqual(guard.read(guard.RUNTIME)["avatars"],["xiaolin"])
        self.assertFalse(guard.read(guard.RUNTIME)["multi_avatar_enabled"])

    def test_two_consecutive_releases_and_stale_replay(self):
        for port in (8776, 8775):
            rec = self.prepared()
            self.assertEqual(rec["port"], port)
            release = Path(rec["release"])
            self.assertFalse((release / "avatar-2d/experiments/presenter-50fps/render50_dit_v2.py").exists())
            self.assertTrue((release / "validate_multi_avatar_release.py").is_file())
            activation.activate(rec)
            self.assertEqual(self.route, port)
            self.assertEqual(self.commands[-1], ("stop", "-t", "45", rec["previous_id"]))
            self.assertEqual(guard.read(guard.RUNTIME)["formal_container"], rec["container"])
            self.assertTrue(self.containers[rec["container"]]["State"]["Running"])
            with self.assertRaises(RuntimeError):
                activation.activate(rec)
        self.assertEqual(len(self.containers), 3)
        self.assertFalse(any(cmd[0] == "rm" for cmd in self.commands))

    def test_live_session_defers_stop_until_safe_retry(self):
        rec = self.prepared()
        self.busy = True
        activation.activate(rec)
        self.assertTrue(self.containers[self.old]["State"]["Running"])
        self.assertEqual(self.route, 8776)
        with self.assertRaisesRegex(RuntimeError, "draining"):
            staging.stage()
        self.assertEqual(guard.read(guard.RECORD), rec)
        self.busy = False
        activation.retire(rec)
        self.assertFalse(self.containers[self.old]["State"]["Running"])
        self.assertEqual(self.route, 8776)
        self.assertEqual(sum(c[-1] == "reload" for c in self.commands), 1)

    def test_spare_requires_verified_draining_and_keeps_old_viewer(self):
        staging.EVAL_KB_DIR.mkdir()
        (staging.EVAL_KB_DIR/"capabilities.sqlite3").touch()
        with self.assertRaises(RuntimeError):
            staging.stage(600,True,spare=True)
        rec = self.prepared()
        self.busy = True
        activation.activate(rec)
        new = staging.stage(600,True,spare=True)
        self.assertEqual(new["port"],8777)
        self.assertEqual(new["draining_id"],rec["previous_id"])
        startup.start(new)
        latest=guard.read(guard.RECORD)
        guard.validate(latest)
        self.busy = False
        activation.activate(latest)
        self.assertEqual(self.route,8777)
        self.assertTrue(self.containers[self.old]["State"]["Running"])
        self.assertFalse(self.containers[rec["container"]]["State"]["Running"])

    def test_wrong_health_id_never_triggers_cutover(self):
        rec = self.prepared()
        self.containers[rec["container"]]["key"] = "stale"
        with self.assertRaisesRegex(RuntimeError, "health timeout"):
            activation.activate(rec)
        self.assert_old_running()

    def test_active_name_port_or_id_cannot_be_reused(self):
        rec = staging.stage()
        for change in (dict(container=self.old), dict(port=8775),
                       dict(previous_id="b" * 64), dict(release=str(self.initial))):
            with self.assertRaises(RuntimeError):
                startup.start(dict(rec, **change))
        self.assertFalse(any(c[0] == "run" for c in self.commands))
        self.assert_old_running()

    def test_unexpected_upstream_rejected(self):
        for text in ("proxy_pass http://127.0.0.1:6445;", guard.NGINX.read_text() * 2):
            with self.assertRaises(RuntimeError):
                guard.upstream(text)

    def test_occupied_port_or_name_never_removes_container(self):
        rec = staging.stage()
        self.port_probe.bind.side_effect = OSError("busy")
        with self.assertRaises(OSError):
            startup.start(rec)
        self.port_probe.bind.side_effect = None
        self.containers[rec["container"]] = {}
        with self.assertRaisesRegex(RuntimeError, "Name already exists"):
            startup.start(rec)
        self.assert_old_running()

    def test_changed_upstream_after_staging(self):
        rec = staging.stage()
        guard.NGINX.write_text("proxy_pass http://127.0.0.1:8776;")
        with self.assertRaises(RuntimeError):
            startup.start(rec)
        self.assertFalse(any(c[0] in ("run", "stop", "rm") for c in self.commands))

    def test_missing_and_stale_validation(self):
        rec = self.prepared()
        with self.assertRaises(RuntimeError):
            activation.activate(dict(rec, candidate_id=rec["previous_id"]))
        path = Path(rec["release"]) / "validation-multi-avatar.json"
        report = guard.read(path)
        for change in (dict(port=8775), dict(release_id="old"), dict(received_fps=30), dict(status="FAILED")):
            guard.save(path, dict(report, **change))
            with self.assertRaises(RuntimeError):
                activation.activate(rec)
        guard.save(path, report)
        (path.parent / "verified.json").unlink()
        with self.assertRaises(FileNotFoundError):
            activation.activate(rec)
        self.assert_old_running()

    def test_restarted_candidate_rejected(self):
        rec = self.prepared()
        self.containers[rec["container"]]["State"]["StartedAt"] = "later"
        with self.assertRaisesRegex(RuntimeError, "restarted"):
            activation.activate(rec)
        self.assert_old_running()

    def test_reload_failure_restores_original(self):
        rec = self.prepared()
        self.fail_reload = True
        with self.assertRaisesRegex(RuntimeError, "reload failure"):
            activation.activate(rec)
        self.assert_old_running()

    def test_front_door_must_serve_candidate(self):
        rec = self.prepared()
        self.wrong_route = True
        with self.assertRaisesRegex(RuntimeError, "health timeout"):
            activation.activate(rec)
        self.assert_old_running()

    def test_metadata_failure_after_reload(self):
        rec = self.prepared()
        save = guard.save

        def fail(path, data):
            if path.name == "activated.json":
                raise OSError("disk full")
            save(path, data)

        with patch.object(guard, "save", side_effect=fail), self.assertRaises(OSError):
            activation.activate(rec)
        self.assert_old_running()


if __name__ == "__main__":
    unittest.main()
