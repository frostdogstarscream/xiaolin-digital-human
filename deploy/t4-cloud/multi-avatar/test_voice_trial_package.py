import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import voice_trial_package as trial


class TrialScope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.original = self.root / "baseline.zip"
        self.files = {}
        for name in set(trial.runtime_layout.peizong_d_sources()) - trial.ADDED | trial.PINNED:
            self.files[name] = b"# fixture\n"
        self.write_archive()

    def write_archive(self):
        sums = trial.manifest(self.files)
        with ZipFile(self.original, "w") as archive:
            for name, body in self.files.items():
                archive.writestr(name, body)
            archive.writestr("SHA256SUMS", sums)
        pins = patch.multiple(trial, BASELINE_ID=trial.digest(sums)[:12],
                              BASELINE_SHA=trial.digest(self.original.read_bytes()))
        pins.start()
        self.addCleanup(pins.stop)

    def test_only_the_frozen_files_and_voice_source_map_are_eligible(self):
        for name, relative in trial.runtime_layout.peizong_d_sources().items():
            if name not in trial.PINNED and name not in trial.OVERLAY:
                self.files[name]=(trial.PROJECT / relative).read_bytes()
        self.write_archive()
        first = self.root / "voice-1.zip"
        second = self.root / "voice-2.zip"
        result = trial.build(self.original, first)
        self.assertEqual(trial.build(self.original, second), result)
        with ZipFile(first) as archive:
            self.assertEqual(set(archive.namelist()), set(self.files) | trial.ADDED | {"SHA256SUMS"})
            self.assertEqual(trial.digest(archive.read("SHA256SUMS"))[:12], result[0])
            for name in trial.PINNED:
                self.assertEqual(archive.read(name), self.files[name])
        with self.assertRaises(FileExistsError):
            trial.build(self.original, first)

    def test_unreviewed_archive_or_network_change_fails_before_output(self):
        target = self.root / "candidate.zip"
        with self.assertRaisesRegex(ValueError, "non-voice"):
            trial.build(self.original, target)
        self.assertFalse(target.exists())
        self.original.write_bytes(b"wrong payload")
        with self.assertRaisesRegex(ValueError, "pinned"):
            trial.build(self.original, target)
        self.assertFalse(target.exists())

    def test_even_matching_manifest_cannot_add_a_settings_file(self):
        self.files["state/settings.json"] = b"{}"
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "layout"):
            trial.load_baseline(self.original)
