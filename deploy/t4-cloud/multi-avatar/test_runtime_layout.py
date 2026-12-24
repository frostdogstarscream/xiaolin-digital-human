"""The source package and the candidate use exactly the same explicit runtime map."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import build_package
import runtime_layout as layout


class LayoutTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.target = self.base / "avatar-2d"
        self.package = self.base / "payload"
        self.app = self.package / "multi_avatar_pkg"

    def test_packaged_and_installed_digests_agree(self):
        build_package.build(self.package)
        files = layout.sources(peizong=True)
        self.assertTrue((self.package / "runtime_layout.py").is_file())
        layout.install(self.app,self.target,require_peizong=True)
        for name, src in files.items():
            target = self.target / ("" if name.startswith("service/") else "experiments") / name
            self.assertEqual(target.read_bytes(), (self.app/name).read_bytes())
            self.assertEqual(target.read_text("utf-8"), (build_package.PROJECT/src).read_text("utf-8"))
        self.assertIn("qwen-realtime-v2/video_policy.py", files)
        self.assertIn("qwen-realtime-v2/capture_session.js", files)
        self.assertEqual(set(self.app.glob("**/test*")),set())

    def test_changed_dependency_fails_before_copying_any_files(self):
        build_package.build(self.package)
        (self.app / layout.QWEN / "capture_session.js").write_bytes(b"partial upload")
        with self.assertRaisesRegex(ValueError,"capture_session"):
            layout.install(self.app,self.target,require_peizong=True)
        self.assertFalse(self.target.exists())

    def test_xiaolin_only_cannot_masquerade_as_dual(self):
        build_package.build(self.package,xiaolin_only=True)
        self.assertFalse((self.app / layout.QWEN / "peizong_library.py").exists())
        self.assertFalse((self.package / "peizong_qa.psv").exists())
        with self.assertRaisesRegex(ValueError,"peizong_library"):
            layout.install(self.app,self.target,require_peizong=True)
        self.assertFalse(self.target.exists())
        layout.install(self.app,self.target,require_peizong=False)
        self.assertTrue((self.target / "experiments" / layout.QWEN / "capture_session.js").exists())

    def test_existing_link_to_a_live_source_is_never_overwritten(self):
        build_package.build(self.package)
        live = self.base / "production.py"
        live.write_text("unchanged")
        installed = self.target / "experiments" / layout.QWEN / "gateway50.py"
        installed.parent.mkdir(parents=True)
        try:
            os.link(live, installed)
        except PermissionError:
            # Restricted Windows scratch volumes can forbid hardlinks. Still
            # exercise the same inode check with a two-link stat result.
            installed.write_bytes(live.read_bytes())
            original_stat = Path.stat
            def stat(path, *args, **kwargs):
                result = original_stat(path, *args, **kwargs)
                if path != installed:
                    return result
                fields = list(result)
                fields[3] = 2
                return os.stat_result(fields)
            with patch.object(Path, "stat", stat), self.assertRaisesRegex(ValueError, "runtime link"):
                layout.install(self.app,self.target,require_peizong=True)
        else:
            with self.assertRaisesRegex(ValueError, "runtime link"):
                layout.install(self.app,self.target,require_peizong=True)
        self.assertEqual(installed.read_text(), "unchanged")
        self.assertEqual(live.read_text(),"unchanged")
        self.assertFalse((self.target / "service").exists())

    def test_duplicate_runtime_entries_fail_closed(self):
        build_package.build(self.package)
        manifest = self.package / "SHA256SUMS"
        line = manifest.read_text().splitlines()[0]
        with manifest.open("a") as stream:
            stream.write(line+"\n")
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            layout.install(self.app,self.target,require_peizong=True)
        self.assertFalse(self.target.exists())

    def test_d_kiosk_pins_the_whole_baseline_and_only_adds_reviewed_modules(self):
        import hashlib
        import json
        build_package.build(self.package, peizong_d=True)
        sources = layout.peizong_d_sources()
        baseline = build_package.HERE / "baselines/peizong-1e0b9ee8e5b2.sha256"
        original = {line.split("  ", 1)[1] for line in baseline.read_text().splitlines()}
        extra = {"avatar-2d/experiments/qwen-realtime-v2/" + name for name in (
            "session_lifecycle.py", "media_session.py", "livetalking_media.py", "peizong_search.py", "capture_session.js", "video_policy.py",
            "role_profiles.py", "seed_events.py", "playback_commands.py", "voice_engine.py", "voice_input.py", "voice_policy.py", "realtime_models.py", "render_backend.py", "rtc_transport.py", "rtc_transport.js", "kiosk_page.py",
        )}
        extra.add("avatar-2d/experiments/presenter-v2-1080/engine_baseline.py")
        for helper in ("lip_stability.py", "render_profiles.py", "render_assets.py"):
            extra.add("deploy/t4-cloud/multi-avatar/presenter-50fps/" + helper)
        # The tools path of this kiosk is a symlink to its read-only runtime volume.
        self.assertFalse(any(name.startswith("avatar-2d/tools/") for name in sources))
        self.assertEqual(set(sources.values()), original | extra)
        actual = {p.relative_to(self.package).as_posix() for p in self.package.rglob("*") if p.is_file()}
        self.assertEqual(actual, set(sources) | {"SHA256SUMS"})
        for line in (self.package / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ",1)
            data = (self.package / name).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(),digest)
            self.assertEqual(data.replace(b"\r\n", b"\n"),
                             (build_package.PROJECT / sources[name]).read_bytes().replace(b"\r\n",b"\n"))
        refs = self.package / "state"
        docs = json.loads((refs / "demo_role_a_studio_kb_20260901.json").read_bytes())
        qa = (refs / "peizong_qa.psv").read_text("utf8").splitlines()
        self.assertEqual(len(docs),10)
        self.assertGreaterEqual(len(qa),68)
        for row in qa:
            idx, question, aliases, answer = row.split("|")
            self.assertTrue(1 <= int(idx) <= len(docs) and question and answer)
        self.assertFalse(self.app.exists())

    def test_cannot_mix_kiosk_profiles_or_overwrite_an_existing_target(self):
        with self.assertRaisesRegex(ValueError, "one avatar profile"):
            build_package.build(self.package, xiaolin_only=True, peizong_d=True)
        self.assertFalse(self.package.exists())
        self.package.mkdir()
        with self.assertRaises(FileExistsError):
            build_package.build(self.package, peizong_d=True)
        self.assertFalse(list(self.package.iterdir()))
