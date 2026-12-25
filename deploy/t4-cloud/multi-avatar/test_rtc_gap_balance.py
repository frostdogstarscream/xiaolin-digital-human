from collections import Counter
import unittest
from unittest.mock import patch

from rtc_gap_balance import (IDENTITY, MEDIANS, TOTALS, comparisons, difference, schedule,
                             score, split, summary)
import rtc_lab_series as tool


def mock_runs():
    rows = []
    for plan in schedule():
        edge = plan['position'] in ('1', '4')
        # The active strategy saves 30 ms. Simply occupying the middle saves 50 ms.
        duration = 180 + 50*int(edge) - 30*int(plan['arm'] == 'B')
        fields = {k: 1 for k in TOTALS + MEDIANS}
        fields.update({k: 'constant' for k in IDENTITY})
        fields.update(later_frozen_ms=duration, later_samples=1, full_samples=11, applied=0)
        rows.append(dict(plan, state='measured', **fields))
    return rows


class Counterbalance(unittest.TestCase):
    def test_same_direct_worker_every_time(self):
        rows = tool.orders('Z')
        self.assertEqual(len(rows), 48)
        self.assertEqual(tool.names('Z'), tool.names('H') | {'rtc_gap_balance.py'})
        self.assertEqual([e['slot'] for e in rows], [f'Z{i:02}' for i in range(1,49)])
        for p, w in zip(rows, tool.wire(rows, 'Z'), strict=True):
            self.assertEqual(w, [p['slot'], p['mode'], p['arm'], 18])
            self.assertEqual(tool.command('Z', p), tool.command('H', p))
            self.assertEqual(tool.command('Z', p)[-6:],
                             ['--gap',p['mode'],'--condition',p['arm'],'--offset','0'])
        for mode in ('cluster', 'spaced'):
            active = [p for p in rows if p['mode']==mode and p['kind']=='exchange']
            self.assertEqual(Counter(p['position']+p['arm'] for p in active),
                             {str(n)+arm: 2 for n in range(1,5) for arm in 'AB'})
            self.assertEqual(Counter(p['pattern'] for p in rows if p['mode']==mode),
                             dict(AAAA=4,BBBB=4,ABBA=8,BAAB=8))

    def test_position_bias_cancels_in_balanced_estimate(self):
        rows = mock_runs()
        groups, blocks, positions, pooled = comparisons(rows)
        self.assertEqual((len(groups),len(blocks),len(positions)), (12,6,24))
        key = 'later_frozen_ms_B_minus_A'
        self.assertEqual(groups[0][key], -80)
        self.assertEqual(groups[1][key], 20)
        self.assertEqual([b[key] for b in blocks if key in b], [-30]*4)
        for item in groups:
            if item['kind']=='same':
                self.assertNotIn(key, item)
                self.assertEqual(item['later_frozen_ms_inner_minus_outer'], -50)
        arms = [r for r in pooled if r['scope']=='all']
        self.assertEqual([x['runs'] for x in arms], [16,16])
        self.assertEqual(arms[1]['later_per_run_ms'] - arms[0]['later_per_run_ms'], -30)
        self.assertEqual(arms[0]['later_samples_ms'], round(16/48,4))

    def test_controls_never_change_endpoint(self):
        rows=mock_runs()
        expected=comparisons(rows)[3]
        for row in rows:
            if row['kind']=='same':
                row.update(later_frozen_ms=7900, full_samples=0)
        self.assertEqual(comparisons(rows)[3], expected)

    def test_missing_excludes_entire_exchange_but_keeps_its_intact_four(self):
        rows=mock_runs()
        rows[0]['state']='failed'
        groups, blocks, positions, pooled = comparisons(rows)
        self.assertEqual([g['state'] for g in groups[:2]], ['incomplete','paired'])
        self.assertEqual(blocks[0]['state'], 'incomplete')
        self.assertEqual(len(positions), 22)
        self.assertEqual([r['runs'] for r in pooled if r['scope']=='all'], [12,12])
        self.assertFalse(any(r['scope']=='block_1' for r in pooled))

    def test_identity_checked_across_both_groups_and_across_blocks(self):
        rows=mock_runs()
        for r in rows[:4]:
            r['browser']='other'
        groups, blocks, _, _ = comparisons(rows)
        self.assertTrue(all(r['state']=='paired' for r in groups))
        self.assertEqual(blocks[0]['state'], 'different')
        for r in rows[:8]:
            r['browser']='other'
        with self.assertRaisesRegex(ValueError,'mixed environment'):
            comparisons(rows)

    def test_schedule_and_metrics_fail_closed(self):
        rows=mock_runs()
        for bad in (rows[1:], rows[::-1], [dict(rows[0],position='2')]+rows[1:]):
            with self.assertRaisesRegex(ValueError,'order'):
                comparisons(bad)
        for val in (-1, float('nan'), None, True):
            with self.subTest(value=val),self.assertRaisesRegex(ValueError,'missing value'):
                summary([dict(rows[0],later_samples=val)])
        with self.assertRaisesRegex(ValueError,'unequal'):
            difference(rows[:3], 'later_samples')

    def test_integer_samples_split_after_fourth_window(self):
        raw=[dict(audio=dict(concealedSamples=15+i,silentConcealedSamples=i),
                  video=dict(freezeCount=i,totalFreezesDuration=.149*i)) for i in range(19)]
        t=split(raw,4)
        self.assertEqual((t['early_samples'],t['full_samples'],t['later_samples'],t['later_silent']),
                         (19,33,14,14))
        self.assertEqual((t['early_freezes'],t['early_frozen_ms']), (4,596))
        with patch('rtc_gap_balance.evaluate', return_value={}):
            with self.assertRaisesRegex(ValueError,'other observations'):
                score(dict(samples=[{'gap':dict(arm='A',schedule='cluster',before=60,
                                               after=60,row=None,enabled=False)}]),schedule()[0])
