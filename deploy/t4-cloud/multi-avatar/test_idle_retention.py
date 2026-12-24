"""Replay the two packaged presenter paths on fictional idle and action indices."""
import ast
import importlib.util
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
PRESENTER = ROOT / "avatar-2d/experiments/presenter-50fps"
ENGINE = Path(__file__).resolve().parent / "presenter-50fps/engine50.py"


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, PRESENTER / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


transitions = load_module("motion_transitions")
scheduler = load_module("idle_scheduler")


def load_presenter(body=None):
    # Reuse the deployed methods without importing CUDA, model or asset loaders.
    methods = {"_apply_bundle_locked", "_advance", "_account_idle"}
    tree = ast.parse(body if body is not None else ENGINE.read_text(encoding="utf8"))
    presenter = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Presenter")
    tree.body = [n for n in presenter.body if isinstance(n, ast.FunctionDef) and n.name in methods]
    scope = dict(IdleScheduler=scheduler.IdleScheduler,
                 LipStability=NS(for_bundle=lambda *args: None), AvatarBundle=object)
    exec(compile(tree, str(ENGINE), "exec"), scope)
    return type("Playback", (), {k: scope[k] for k in methods if k in scope})


def fixture(with_transitions):
    segments = [dict(start=k, end=k + 10) for k in (0, 10, 20)]
    entries = [dict(idle_index=k, cost=k, start=31, end=33) for k in (9, 19, 29)]
    transition = dict(version="fixture", entries={"wave": entries},
                      returns={"wave": dict(start=34, end=36, idle_index=8)},
                      idle_joins={"9:10": dict(start=4, end=6)})
    return NS(model=None, idle_plan=dict(segments=segments), avatar_id="fictional", lipsync_model="none",
              clips={"wave": (None, range(5))}, clip_lengths=lambda: {"wave": 5, "idle": 30},
              transition_plan=transition if with_transitions else None)


def make_player(player, assets, bounded):
    obj = player()
    obj.lock = threading.Lock()
    obj.opt = NS(r=0)
    if bounded is not None:
        obj.opt.bounded_idle_history = bounded
    obj.batch_size = 1
    obj._alpha_cache = {}
    obj.stats = dict(motion_frames=0, idle_frames=0)
    obj.motion_requested = None
    obj._distance = lambda prev, start: abs(prev[1] - start) * .01
    obj._apply_bundle_locked(assets)
    obj.idle_scheduler.rng.seed(42)
    return obj


class IdleRetentionTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(sys.modules, {"motion_transitions": transitions})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.player = load_presenter()

    def test_trim_never_changes_pose_or_counts(self):
        for bridges in (False, True):
            assets = fixture(bridges)
            original = make_player(self.player, assets, None)
            bounded = make_player(self.player, assets, True)
            for i in range(14000):
                if i % 101 == 37:
                    original.motion_requested = bounded.motion_requested = "wave"
                self.assertEqual(original._advance([]), bounded._advance([]))
                self.assertEqual(original.stats, bounded.stats)
                self.assertEqual(original.idle_scheduler.history[-64:], bounded.idle_scheduler.history)
                self.assertEqual(original.stats["idle_segment_switches"], len(original.idle_scheduler.history))
            self.assertGreater(bounded._discarded_idle, 800)
            self.assertGreater(bounded.stats["motion_frames"], 0)
            if bridges:
                self.assertGreater(bounded.stats["actions_completed"]["wave"], 0)
            bounded._apply_bundle_locked(fixture(not bridges))
            self.assertEqual(bounded._discarded_idle, 0)
            self.assertEqual(bounded.idle_scheduler.history, [])
            bounded._advance([])
            self.assertEqual(bounded.stats["idle_segment_switches"], 1)

    def test_only_explicit_true_limits_history(self):
        for option in (False, None, 1, "1"):
            obj = make_player(self.player, fixture(False), option)
            for _ in range(700):
                obj._advance([])
            self.assertEqual(len(obj.idle_scheduler.history), 70)
            self.assertIsNone(obj._discarded_idle)
