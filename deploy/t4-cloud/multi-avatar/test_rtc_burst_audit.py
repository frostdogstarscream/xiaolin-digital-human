import unittest
from rtc_burst_audit import ANCHOR_MS, PERIOD_MS, compare, phase


class PacketBurstAudit(unittest.TestCase):
    base=dict(run='trace',slot='M44',mode='phrases',route_ok='1',protocol='udp',parallel='0')
    row=dict(run='trace',time_ms=ANCHOR_MS,window_ms=1000,audio_lost=0,video_lost=0,
             receive_gap_ms=0,freeze_ms=0,freezeCount=0,route_id=1,window=1)

    def check(self,changes,**trial):
        return compare([dict(self.base,**trial)],
                       [dict(self.row,window=n,**r) for n,r in enumerate(changes)],['M44'])

    def test_period_both_sides_and_boundaries(self):
        self.assertEqual(phase(ANCHOR_MS-3*PERIOD_MS-1),(-3,-1))
        self.assertEqual(phase(ANCHOR_MS+10*PERIOD_MS+10001),(10,10001))
        summary,cycles=self.check([
            dict(time_ms=ANCHOR_MS-10000,window_ms=500,audio_lost=5),
            dict(time_ms=ANCHOR_MS,video_lost=100,receive_gap_ms=140),
            dict(time_ms=ANCHOR_MS+10000,freeze_ms=211,freezeCount=1),
            dict(time_ms=ANCHOR_MS+10001,window_ms=1800,video_lost=3),
            dict(time_ms=ANCHOR_MS+PERIOD_MS+555,video_lost=1)])
        self.assertEqual(summary['near']['cycles'],2)
        self.assertEqual(summary['near']['covered_centers'],2)
        self.assertEqual(summary['near']['burst_windows'],2)
        self.assertEqual(summary['near']['burst_cycles'],1)
        self.assertEqual(summary['near']['observed_seconds'],3.5)
        self.assertEqual(summary['near']['audio_lost_per_min'],85.714)
        self.assertEqual(summary['near']['gaps_140ms'],1)
        self.assertEqual(summary['near']['freeze_ms'],211)
        self.assertEqual(summary['other']['video_lost_per_min'],100)
        self.assertEqual(len(cycles),3)

    def test_missing_is_not_zero(self):
        s,_=self.check([dict(route_id=3),dict(window_ms=499),dict(audio_lost=None),
                        dict(window_ms=1801),dict(freeze_ms=None,receive_gap_ms=None)])
        self.assertEqual(s['near']['windows'],1)
        self.assertEqual(s['near']['missing_gap'],1)
        self.assertEqual(s['near']['missing_duration'],1)
        self.assertIsNone(s['other']['audio_lost_per_min'])
        self.assertEqual(sum(s['excluded'].values()),4)
        s,_=self.check([])
        self.assertEqual(s['missing_slots'],['M44'])

    def test_excluded_confounders(self):
        for trial in (dict(mode='reconnect'),dict(protocol='tcp'),dict(parallel=1),dict(route_ok=0),
                      dict(status='guard_stop'),dict(relay='udp')):
            s,cycles=self.check([dict(video_lost=2)],**trial)
            self.assertEqual(cycles,[])
            self.assertEqual(sum(s['excluded'].values()),1)
            self.assertEqual(s['near']['windows'],0)

    def test_invalid_slots_or_reused_window(self):
        for runs,rows,slots in (([],[],[]),([self.base],[],['M44','M44']),
                                 ([self.base],[],['M45']),([self.base],[self.row]*2,['M44'])):
            with self.assertRaises(ValueError):
                compare(runs,rows,slots)
