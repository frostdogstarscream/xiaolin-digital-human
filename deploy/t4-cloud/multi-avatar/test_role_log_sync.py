"""One display, two log layouts, no production paths."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from release_safety import log_root, sync_logs


def create(release, role, value):
    root = log_root(release, role)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "dialogue_logs.sqlite3")) as db:
        db.execute("CREATE TABLE events (v TEXT)")
        db.execute("INSERT INTO events VALUES (?)", (value,))
        db.commit()
    (root / "logs/dialogue-2026-01-01.jsonl").write_text(value)
    return root


def content(root):
    with closing(sqlite3.connect((root / "dialogue_logs.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
        row = db.execute("SELECT v FROM events").fetchone()[0]
    return row, (root / "logs/dialogue-2026-01-01.jsonl").read_text()


class RoleLogSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "from"
        self.dst = Path(tmp.name) / "to"
        for release in (self.src, self.dst):
            (release / "state").mkdir(parents=True)

    def test_only_selected_role_in_both_directions(self):
        a = create(self.src, 'amber', 'current')
        b = create(self.src, 'blue', 'other')
        before = create(self.dst, 'amber', 'previous')
        preserved = create(self.dst, 'blue', 'untouched')
        sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(before), ('current', 'current'))
        self.assertEqual(content(preserved), ('untouched', 'untouched'))
        self.assertEqual(len(list(self.dst.glob("before-sync-*"))), 1)
        self.assertEqual(len(list(self.dst.glob("before-logs-*/dialogue-*.jsonl"))), 1)
        with closing(sqlite3.connect(before / "dialogue_logs.sqlite3")) as db:
            db.execute("UPDATE events SET v='fresh'")
            db.commit()
        sync_logs(self.dst, self.src, 'amber')
        self.assertEqual(content(a), ('fresh', 'current'))
        self.assertEqual(content(b), ('other', 'other'))

    def test_legacy_does_not_populate_new_scope(self):
        old = create(self.src, None, 'unknown')
        scoped = create(self.dst, 'amber', 'clean')
        sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(old), ('unknown', 'unknown'))
        self.assertEqual(content(scoped), ('clean', 'clean'))
        self.assertFalse((self.dst / 'state/dialogue_logs.sqlite3').exists())

    def test_rollback_keeps_classified_records_out_of_legacy(self):
        scoped = create(self.src, 'amber', 'scoped')
        create(self.src, 'blue', 'no')
        legacy = create(self.dst, None, 'legacy')
        sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(legacy), ('legacy', 'legacy'))
        self.assertEqual(content(log_root(self.dst, 'amber')), content(scoped))
        self.assertFalse(log_root(self.dst, 'blue').exists())

    def test_missing_or_unknown_role_never_uses_legacy(self):
        create(self.src, None, 'unclassified')
        create(self.src, 'blue', 'other')
        amber = create(self.dst, 'amber', 'prior')
        for role in (None, '', 'amber', '../blue', 'BLUE'):
            with self.assertRaises(RuntimeError):
                sync_logs(self.src, self.dst, role)
        self.assertEqual(content(amber), ('prior', 'prior'))

    def test_aliased_archive_fails_before_overwrite(self):
        root = create(self.src, 'blue', 'other')
        amber = create(self.src, 'amber', 'new')
        target = create(self.dst, 'amber', 'prior')
        (amber / 'logs/dialogue-2026-01-02.jsonl').hardlink_to(
            root / 'logs/dialogue-2026-01-01.jsonl')
        with self.assertRaisesRegex(RuntimeError, 'daily log alias'):
            sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(target), ('prior', 'prior'))

    def test_first_cutover_is_not_ready_for_a_different_role(self):
        create(self.src, None, 'unknown')
        prior = create(self.dst, 'blue', 'blue')
        with self.assertRaisesRegex(RuntimeError, 'Missing role database'):
            sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(prior), ('blue', 'blue'))

    def test_legacy_pair_unchanged(self):
        old = create(self.src, None, 'prior')
        replica = create(self.dst, None, 'dest')
        sync_logs(self.src, self.dst, 'amber')
        self.assertEqual(content(old), content(replica))


if __name__ == '__main__':
    unittest.main()
