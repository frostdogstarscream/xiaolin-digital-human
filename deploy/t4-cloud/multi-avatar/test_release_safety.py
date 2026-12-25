"""Host deployment rehearsal. No Docker, GPU or production files needed."""
import contextlib
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import test_blue_green as fixture
import release_guard as guard
import release_safety as safety
import rollback_xiaolin
import stage_multi_avatar_release as stage
import start_multi_avatar_candidate as start
import activate_multi_avatar_release as activate


class ReleaseSafety(unittest.TestCase):
    def setUp(self):
        self.fixture = f = fixture.ReleaseTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        guard.NGINX.write_text("listen 6444 ssl;\n" + guard.NGINX.read_text())
        self.original = guard.NGINX.read_text()
        f.containers[f.old].update(single=True, key=f.initial.name[-12:],
                                   HostConfig=dict(RestartPolicy={"Name":"unless-stopped"}))
        guard.save(f.initial / "state/settings.json", dict(revision=1,avatar_id="xiaolin"))
        self.append(f.initial, "first")
        admin=guard.DEPLOY / "secrets/xiaolin-admin.key"
        admin.parent.mkdir()
        admin.write_bytes(b"dummy")
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(Path,"is_socket",return_value=True))
        stack.enter_context(patch.object(safety,"wait_http"))
        original=safety.fingerprint
        stack.enter_context(patch.object(safety,"fingerprint",lambda rec:original(rec,stage.PEIZONG_SRC)))
        guard.health.side_effect=lambda p:dict(f.health(p),log_writer=dict(pending=0))
        def docker(*args, **kw):
            if args[0]=="start":
                self.assertEqual(args[1],f.containers[f.old]["Id"])
                f.containers[f.old]["State"]["Running"]=True
                return ""
            result=f.docker(*args,**kw)
            if args[0]=="exec" and args[1]!="xiaolin-nginx-1":
                rec=guard.read(guard.RECORD)
                if "--switch" in args:
                    guard.save(Path(rec["release"])/"switch-validation.json",
                               dict(release_id=rec["release_id"],passed=True,returned="qwen-audio-3.1-realtime-flash"))
                guard.save(Path(rec["release"])/"normal-validation.json",
                           dict(release_id=rec["release_id"],kiosk=True,model="qwen-audio-3.1-realtime-flash",
                                m31=True,turns=2,access=True,wake=True,interrupt=True))
            return result
        guard.docker.side_effect=docker
        stage.stage(600,True,kiosk=True)
        real_stat=Path.stat
        def stat(path,*a,**kw):
            st=real_stat(path,*a,**kw)
            if path==admin:
                return type(st)((0o100600,*st[1:]))
            return st
        with patch.object(Path,"stat",stat):
            start.start(guard.read(guard.RECORD))
        self.record=guard.read(guard.RECORD)
        self.release=Path(self.record["release"])
        guard.validate(self.record)

    def append(self,root,value):
        with contextlib.closing(sqlite3.connect(root/"state/dialogue_logs.sqlite3")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS events (val TEXT)")
            db.execute("INSERT INTO events VALUES(?)",(value,))
            db.commit()

    def rows(self,root):
        with contextlib.closing(sqlite3.connect(root/"state/dialogue_logs.sqlite3")) as db:
            return [r[0] for r in db.execute("SELECT val FROM events ORDER BY rowid")]

    def test_switch_and_restore(self):
        self.append(self.fixture.initial,"after staging")
        daily=Path("state/logs/dialogue-2026-12-22.jsonl")
        (self.fixture.initial/daily).parent.mkdir(exist_ok=True)
        (self.fixture.initial/daily).write_bytes(b"{}")
        activate.activate(self.record)
        self.assertIn(safety.RULE,guard.NGINX.read_text())
        self.assertEqual(self.rows(self.release),["first","after staging"])
        self.assertEqual((self.release/daily).read_bytes(),b"{}")
        self.append(self.release,"after promotion")
        rollback_xiaolin.rollback(self.record["release_id"])
        self.assertEqual(self.rows(self.fixture.initial),["first","after staging","after promotion"])
        self.assertEqual(self.original,guard.NGINX.read_text())
        self.assertEqual(guard.active()[0]["formal_container"],self.fixture.old)

    def test_scoped_switch_and_restore_skip_legacy_and_other_role(self):
        from test_role_log_sync import create, content
        old, new = self.fixture.initial, self.release
        role = guard.read(new / "state/settings.json")["avatar_id"]
        primary = create(old, role, "primary")
        other = create(old, "other", "untouched")
        live = create(new, role, "initial")
        self.append(old, "unclassified")
        activate.activate(self.record)
        self.assertEqual(content(live), ("primary", "primary"))
        self.assertFalse(safety.log_root(new, "other").exists())
        with contextlib.closing(sqlite3.connect(live / "dialogue_logs.sqlite3")) as db:
            db.execute("UPDATE events SET v='after'")
            db.commit()
        rollback_xiaolin.rollback(self.record["release_id"])
        self.assertEqual(content(primary), ("after", "primary"))
        self.assertEqual(content(other), ("untouched", "untouched"))
        self.assertEqual(self.rows(old), ["first", "unclassified"])
        self.assertEqual(self.original, guard.NGINX.read_text())

    def test_source_changed(self):
        (self.release/"avatar-2d/experiments/qwen-realtime-v2/demo.js").write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError,"Changed installed"):
            activate.activate(self.record)
        self.fixture.assert_old_running()

    def test_settings_changed(self):
        path=self.release/"state/settings.json"
        guard.save(path,dict(guard.read(path),revision=99))
        with self.assertRaisesRegex(RuntimeError,"after validation"):
            activate.activate(self.record)
        self.fixture.assert_old_running()

    def test_connected_or_writing(self):
        for change in (dict(session_present=True),dict(wake_listening=True),dict(rtc_state="connected"),
                       dict(log_writer=dict(pending=1))):
            with self.assertRaises(RuntimeError):
                safety.idle(dict(guard.health(8775),**change))
        self.fixture.busy=True
        with self.assertRaises(RuntimeError):
            activate.activate(self.record)
        self.fixture.assert_old_running()

    def test_failed_drain_restores_existing_route(self):
        safety.wait_http.side_effect=RuntimeError("failed drain")
        with self.assertRaisesRegex(RuntimeError,"failed drain"):
            activate.activate(self.record)
        self.assertEqual(self.original,guard.NGINX.read_text())
        self.fixture.assert_old_running()
