import unittest

from compare_rtc_trials import observed, summarize


class MatchedTrials(unittest.TestCase):
    def calibrated(self):
        turns=[t for t in self.turns if int(t['turn'])<=3]
        for r in self.runs:
            r.update(mode='calibrated',model='qwen-audio-3.1-realtime-flash',ice='relay',relay='tcp',
                     observed='3',metered='3',shape_checks='3',head_tail='3',timer='credit16-v1',
                     route_before='12',route_after='12',peer_stable='1',rx_bytes='550000',
                     config=r['arm']+'-policy',wake_status='on_time',tx_trace='0',target_fps='50',
                     profile='tcp6-stall300-period6',link_bytes='330000',pauses='4',link_closed='1',
                     link_written='329000',link_drained='329000',proxy_port='19492')
        return turns

    def switch_rows(self):
        turns=self.calibrated()
        for r in self.runs:
            on=r['arm']=='B'
            r.update(config='b4small' if on else 'b4slice',build='same',slice_enabled='True',
                     small_enabled=str(on),pause_enabled='False',pause_vad='600',pause_barge='False',
                     pause_kiosk='True',small_frames='320',small_spread='315' if on else '0')
        return turns

    def test_pressure_requires_matched_shape_and_actual_read_limit(self):
        turns=self.switch_rows()
        for r in self.runs:
            r.update(config='b4slice',margin_enabled='False',small_enabled='False',reader_verified='1',
                     reader_limit='524288' if r['arm']=='B' else '65536',reader_readout='330000',
                     reader_overflow='0',reader_invalid='0',tcp_reason='consistent')
        for mode in ('calibrated','calibrated_rate'):
            if mode=='calibrated_rate':
                for r in self.runs:
                    r.update(mode=mode,profile=mode,pauses='0',proxy_port='19493')
            def check():
                return summarize(self.runs,turns,'A','B',['1'],mode=mode,model='flash',switch='pressure')
            self.assertEqual(check()['results']['B']['n'],6)
            for k in ('tcp_reason','reader_limit','reader_verified','reader_readout','profile','pauses'):
                old=self.runs[1].pop(k)
                with self.assertRaises(ValueError):
                    check()
                self.runs[1][k]=old

    def test_same_package_requires_explicit_pair_and_measured_activation(self):
        turns=self.switch_rows()
        def compare(switch):
            return summarize(self.runs,turns,'A','B',['1'],mode='calibrated',model='flash',switch=switch)
        self.assertEqual(compare('small')['results']['B']['n'],6)
        for switch in (None,'pause','other'):
            with self.assertRaises(ValueError):
                compare(switch)
        for index,k,v in [(0,'small_spread','1'),(1,'small_enabled','False'),(2,'small_frames',''),
                          (1,'small_spread','0'),(1,'small_spread','321'),(1,'pause_enabled','True'),
                          (0,'build','other'),(3,'config','b4small'),(2,'pause_vad','650'),
                          (1,'slice_enabled','False'),(3,'pause_barge','True')]:
            saved=self.runs[index][k]
            self.runs[index][k]=v
            with self.assertRaises(ValueError):
                compare('small')
            self.runs[index][k]=saved
        for r in self.runs:
            if r['arm']=='B':
                r['history']='256'
        with self.assertRaises(ValueError):
            compare('small')

    def test_relay_start_only_credits_measured_target_and_release(self):
        turns=self.switch_rows()
        for r in self.runs:
            on=r['arm']=='B'
            r.update(config='b4start' if on else 'b4slice',small_enabled='False',small_spread='0',
                     relay_start='5m' if on else '',margin_enabled='False',initial_frames='50',
                     initial_bytes='718934',start_frames='19' if on else '',start_exit='1' if on else '')
        def compare():
            return summarize(self.runs,turns,'A','B',['1'],model='flash',mode='calibrated',switch='relay-start')
        self.assertEqual(compare()['results']['B']['n'],6)
        self.runs[2].update(start_frames='50',start_exit='2')
        self.assertEqual(compare()['results']['B']['n'],6)
        for i,k,v in [(1,'start_frames','0'),(1,'start_exit','3'),(2,'start_frames','51'),
                      (3,'start_frames','42'),(0,'relay_start','5m'),(0,'initial_bytes','0'),
                      (1,'initial_frames','49'),(2,'start_exit','1'),(0,'margin_enabled','True')]:
            saved=self.runs[i][k]
            self.runs[i][k]=v
            with self.assertRaises(ValueError):
                compare()
            self.runs[i][k]=saved

    def test_repair_control_must_account_for_every_request_and_actual_skip(self):
        turns=self.switch_rows()
        for r in self.runs:
            on=r['arm']=='B'
            r.update(config='b4rtt' if on else 'b4observe',small_enabled='False',small_spread='0',
                     margin_enabled='False',repair_meter='25',repair_guard='25' if on else '0',
                     repair_first='34',repair_repeats='11',repair_candidates='6',repair_payload='7080',
                     nack_requests='46',missed='1',coalesced='7' if on else '1',rtt_skips='6' if on else '')
        def compare():
            return summarize(self.runs,turns,'A','B',['1'],model='flash',mode='calibrated',switch='repair')
        compare()
        for arm,key,value in [(0,'repair_guard','25'),(0,'rtt_skips','0'),(1,'repair_first',''),
                              (1,'rtt_skips','5'),(1,'repair_guard','23'),(1,'repair_payload','0'),
                              (2,'nack_requests','50'),(2,'coalesced','3'),(3,'repair_repeats','12')]:
            row=self.runs[arm]
            prev=row[key]
            row[key]=value
            with self.assertRaises(ValueError):
                compare()
            row[key]=prev
        for row in self.runs:
            row.update(repair_first='0',repair_repeats='0',repair_candidates='0',repair_payload='0',
                       nack_requests='0',missed='0',coalesced='0',rtt_skips='0' if row['arm']=='B' else '')
        compare()

    def test_paired_buffer_requires_measured_use_in_the_shaped_link(self):
        turns=self.switch_rows()
        for r in self.runs:
            on=r['arm']=='B'
            r.update(config='b4align' if on else 'b4slice',small_enabled='False',small_spread='0',
                     buffer_policy='align' if on else '',margin_enabled='False',
                     align_samples='27' if on else '',align_eligible='3' if on else '',
                     align_active='6' if on else '0')
        def compare():
            return summarize(self.runs,turns,'A','B',['1'],model='flash',mode='calibrated',switch='align')
        compare()
        for arm,key,value in [(0,'align_active','1'),(1,'align_active','0'),(1,'align_eligible','0'),
                              (1,'align_samples','4'),(1,'buffer_policy','fixed'),(2,'relay_start','5m')]:
            row=self.runs[arm]
            prev=row.get(key,'')
            row[key]=value
            with self.assertRaises(ValueError):
                compare()
            row[key]=prev

    def test_pause_switch_requires_ordinary_and_both_controls(self):
        self.switch_rows()
        for r in self.runs:
            on=r['arm']=='B'
            r.update(mode='ordinary',ice='prflx',relay='',observed='6',metered='6',
                     shape_checks='6',head_tail='6',pauses='0',link_bytes='0',timer='',proxy_port='',
                     config='b4margin' if on else 'b4slice',small_enabled='False',small_spread='',
                     pause_enabled=str(on),margin_enabled=str(on))
        def compare():
            return summarize(self.runs,self.turns,'A','B',['1'],model='flash',switch='pause')
        self.assertEqual(compare()['results']['A']['n'],12)
        for r in self.runs:
            r['early_enabled']=str(r['arm']=='B')
            if r['arm']=='B':
                r['config']='b4early'
        early = lambda: summarize(self.runs,self.turns,'A','B',['1'],model='flash',switch='early')
        self.assertEqual(early()['results']['B']['n'],12)
        with self.assertRaises(ValueError):
            compare()
        self.runs[1]['early_enabled']='False'
        with self.assertRaises(ValueError):
            early()
        bounded = [dict(row, config='b4grace' if row['arm']=='B' else 'b4early',
                        margin_enabled='True', early_enabled='True', pause_enabled='True',
                        grace_enabled=str(row['arm']=='B')) for row in self.runs]
        def check_grace():
            return summarize(bounded,self.turns,'A','B',['1'],model='flash',switch='grace')
        self.assertEqual(check_grace()['results']['B']['n'],12)
        for i,k in ((0,'early_enabled'),(1,'grace_enabled'),(2,'margin_enabled'),(3,'grace_enabled')):
            value = bounded[i].pop(k)
            with self.assertRaises(ValueError):
                check_grace()
            bounded[i][k] = value
        for r in self.runs:
            r.pop('early_enabled')
            if r['arm']=='B':
                r['config']='b4margin'
        for i,k in [(0,'margin_enabled'),(1,'pause_enabled'),(2,'margin_enabled'),(3,'peer_stable')]:
            old=self.runs[i].pop(k)
            with self.assertRaises(ValueError):
                compare()
            self.runs[i][k]=old

    def test_calibrated_evidence_and_freeze_duration_normalization(self):
        turns=self.calibrated()
        self.runs[0].pop('age_512_1023')
        self.runs[1].update(freezes='2',freeze_ms='500')
        def compare():
            return summarize(self.runs,turns,'A','B',['1'],mode='calibrated',model='flash')
        self.assertEqual(compare()['results']['B']['freezes_per_minute'],1)
        self.assertIsNone(compare()['results']['A']['age_512_1023'])
        self.assertEqual(compare()['results']['B']['freeze_ms_per_minute'],250)
        original=self.runs[0].copy()
        for key,val in [('timer','legacy'),('timer',''),('mode','weak'),('link_written','0'),
                        ('link_closed','0'),('link_drained','2'),('proxy_port','19485'),
                        ('pauses','0'),('entry','6444'),('route_after','2'),('peer_stable','0'),
                        ('target_fps','25'),('site',''),('parallel','1'),('config','other'),
                        ('wake_status','late'),('rx_bytes','0'),('tx_trace','1'),('port','')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.runs[0]=dict(original,**{key:val})
                compare()
        self.runs[0]=original
        self.runs.append(dict(original,block='ignored'))
        with self.assertRaises(ValueError):
            compare()

    def test_strict_never_hides_failed_siblings_or_reuses_controls(self):
        turns=self.calibrated()
        self.runs.append(dict(self.runs[0],run='late',status='late'))
        def compare(**options):
            summarize(self.runs,turns,'A','B',['1'],mode='calibrated',model='flash',**options)
        with self.assertRaises(ValueError):
            compare()
        report=observed(self.runs,turns,'A','B',['1'],mode='calibrated',model='flash')
        self.assertEqual(report['A']['attempts'],3)
        self.assertEqual(report['A']['failed'],['late'])
        self.runs.pop()
        with self.assertRaises(ValueError):
            compare(previous_control=True)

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
