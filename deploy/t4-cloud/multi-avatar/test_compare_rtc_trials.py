import unittest

from compare_rtc_trials import observed, summarize


class MatchedTrials(unittest.TestCase):
    def setUp(self):
        self.runs=[]
        self.turns=[]
        for i,arm in enumerate('ABBA'):
            row=dict(block='1',site='D',mode='ordinary',arm=arm,run=str(i),status='ok',route_ok='1',
                     width='1080',height='1920',stable='True',released='True',restarts='0',
                     windows='56',model='qwen-audio-3.1-realtime-plus',aligned='100',speech='100',
                     gaps='0',errors='0',test='bench',entry='6445',port='10347',browser='edge',
                     material='D',lip='V5',precision='half',codec='H264',build=arm,pacing='',
                     history='512',playout='60',decode_fps='50',submit_fps='49.9',callback_fps='47.5',
                     av_ms='30',detail='200',burst_peak='10000',max_gap_ms='67',freezes='0',
                     freeze_ms='0',video_lost='0',audio_lost='0',dropped='0',nack_requests='0',
                     missed='0',age_512_1023='0',parallel='0',observed='6',metered='6',
                     shape_checks='6',head_tail='6',mbps='7.5',seconds='60',concealed='300',
                     ice='prflx',relay='',protocol='udp',
                     probe_gaps='0',av_p95='90')
            self.runs.append(row)
            for j in range(1,7):
                self.turns.append(dict(run=str(i),turn=str(j),firstMs='2100',asrMs='750',
                    modelMs='800',renderMs='310',browserMs='240',input_wait_ms='60',lookahead_ms='160',stop_to_created_ms='100',
                    infer_batch_ms='40',rtc_queue_ms='50',created_to_pcm_ms='700'))

    def test_notice_offset_is_signed_but_elapsed_time_must_be_positive(self):
        self.turns[0]['browserMs']='-16'
        s=summarize(self.runs,self.turns,'A','B',['1'])
        self.assertEqual(s['results']['A']['late_notices'],1)
        self.assertEqual(s['results']['A']['browserMs']['low'],-16)
        self.turns[0]['firstMs']='-16'
        with self.assertRaises(ValueError):
            summarize(self.runs,self.turns,'A','B',['1'])

    def test_keep_freeze_and_latency_outlier(self):
        self.runs[1].update(freezes='1',freeze_ms='660')
        self.turns[11]['firstMs']='4100'
        s=summarize(self.runs,self.turns,'A','B',['1'])
        self.assertTrue(s['latency_review'])
        self.assertEqual(s['results']['B']['freeze_ms'],660)
        self.assertEqual(s['results']['B']['concealed_per_second'],5)
        self.assertEqual(s['results']['B']['firstMs']['p95'],4100)

    def test_media_incidents_are_visible_even_with_fast_complete_answers(self):
        self.runs[0].update(video_lost='2')
        self.runs[1].update(submit_fps='17.7',freezes='22',freeze_ms='20037')
        self.runs[2].update(audio_lost='1')
        report=summarize(self.runs,self.turns,'A','B',['1'])
        self.assertFalse(report['latency_review'])
        self.assertTrue(report['media_review'])
        incidents=report['results']['B']['media_incidents']
        self.assertEqual([row['run'] for row in incidents],['1','2'])
        self.assertEqual(incidents[0]['submit_fps'],17.7)
        self.assertEqual(incidents[1]['audio_lost'],1)
        self.assertEqual(len(report['results']['A']['media_incidents']),1)

    def test_control_incident_does_not_mark_clean_candidate(self):
        self.runs[0].update(dropped='1')
        self.assertFalse(summarize(self.runs,self.turns,'A','B',['1'])['media_review'])

    def test_incomplete_block_counts_wake_failures_and_keeps_slow_sibling(self):
        self.runs[1]['status']='wake_error'
        self.turns[17]['firstMs']='3900'
        with self.assertRaises(ValueError):
            summarize(self.runs,self.turns,'A','B',['1'])
        b=observed(self.runs,self.turns,'A','B',['1'])['B']
        self.assertEqual((b['attempts'],b['completed'],b['failed'],b['n']),(2,1,['1'],6))
        self.assertEqual(b['firstMs']['high'],3900)

    def test_reject_mixed_or_incomplete_windows(self):
        for key,val in [('arm','B'),('status','review'),('build','X'),('route_ok','0'),
                        ('browser','other'),('aligned','99'),('gaps','1'),('width','720'),('site','other'),
                        ('head_tail','5'),('metered','5'),('history','1024'),('submit_fps','nan')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                summarize([dict(self.runs[0],**{key:val})]+self.runs[1:],self.turns,'A','B',['1'])
        with self.assertRaises(ValueError):
            summarize(self.runs,self.turns[:-1],'A','B',['1'])

    def test_overlapping_blocks_cannot_skip_a_failed_or_non_control_neighbor(self):
        self.runs[0]['block']='0'
        def compare():
            return summarize(self.runs,self.turns,'A','B',['1'],previous_control=True)
        self.assertEqual(compare()['results']['A']['n'],12)
        self.runs.insert(1,dict(self.runs[0],run='attempt',status='guard_stop'))
        with self.assertRaises(ValueError):compare()
        self.runs[1].update(status='ok',arm='C')
        with self.assertRaises(ValueError):compare()

    def test_flash_tcp_cannot_be_pooled_with_other_models_or_udp_turn(self):
        turns=[t for t in self.turns if int(t['turn'])<=3]
        for r in self.runs:
            r.update(mode='relay_tcp',model='qwen-audio-3.1-realtime-flash',ice='relay',relay='tcp',
                     observed='3',metered='3',shape_checks='3',head_tail='3')
        def compare():
            return summarize(self.runs,turns,'A','B',['1'],mode='relay_tcp',model='flash')
        self.assertEqual(compare()['results']['A']['n'],6)
        self.runs[0]['relay']='udp'
        with self.assertRaises(ValueError):compare()
        self.runs[0].update(relay='tcp',model='qwen-audio-3.1-realtime-plus')
        with self.assertRaises(ValueError):compare()
        with self.assertRaises(ValueError):
            observed(self.runs,turns,'A','B',['1'],model='flash',mode='relay_tcp')

    def test_link_shaping_requires_observed_bytes_and_scheduled_stalls(self):
        turns=[t for t in self.turns if int(t['turn'])<=3]
        for r in self.runs:
            r.update(mode='weak',model='qwen-audio-3.1-realtime-flash',ice='relay',relay='tcp',
                     observed='3',metered='3',shape_checks='3',head_tail='3',
                     profile='tcp6-stall300-period6',link_bytes='123456',pauses='4')
        def compare(mode='weak'):
            return summarize(self.runs,turns,'A','B',['1'],mode=mode,model='flash')
        self.assertFalse(compare()['parallel_review'])
        self.runs[2]['parallel']='1'
        self.assertTrue(compare()['parallel_review'])
        self.runs[1]['pauses']='0'
        with self.assertRaises(ValueError):
            compare()
        for r in self.runs:
            r['mode']='relay_tcp'
        with self.assertRaises(ValueError):
            compare('relay_tcp')
